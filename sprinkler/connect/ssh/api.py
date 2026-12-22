"""SSH 统一封装：ssh.* 能力层（核心）。"""

from __future__ import annotations

import dataclasses
import os
import shlex
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from typing import Any, Callable, Iterable, List, Optional, Sequence, Tuple

from sprinkler.connect.base import ResultProcessor
from sprinkler.connect.npu_access import npu_ssh_argv
from sprinkler.connect.targets import ConnectionTarget
from sprinkler.utils import ssh_probe as _probe
from sprinkler.utils.ssh_probe import (
    ERR_AUTH,
    ERR_CONFIG,
    ERR_DEPENDENCY,
    ERR_NONE,
    ERR_OTHER,
    ERR_TIMEOUT,
    classify_ssh_error,
)

__all__ = ["ssh", "Session", "SSHError", "TRANSPORTS"]

TRANSPORT_AUTO = "auto"
TRANSPORT_SYSTEM = "system"
TRANSPORT_PARAMIKO = "paramiko"
TRANSPORTS = (TRANSPORT_AUTO, TRANSPORT_SYSTEM, TRANSPORT_PARAMIKO)

AUTH_AUTO = "auto"
AUTH_KEY = "key"
AUTH_PASSWORD = "password"
AUTHS = (AUTH_AUTO, AUTH_KEY, AUTH_PASSWORD)

#: 系统 ssh 的通用选项：禁止交互、不写 known_hosts、只留错误行
SYSTEM_SSH_OPTIONS = (
    "-o", "BatchMode=yes",
    "-o", "StrictHostKeyChecking=accept-new",
    "-o", "LogLevel=ERROR",
)

_BACKEND_SYSTEM = "ssh_system"
_BACKEND_PARAMIKO = "ssh_paramiko"
DEFAULT_TIMEOUT = 60
DEFAULT_CONNECT_TIMEOUT = 10
DEFAULT_WORKERS = 8


_RESULT_KEYS = (
    "target", "host", "port", "user", "backend", "cabinet_name", "kind", "node",
    "cmd", "ok", "rc", "error_type", "stdout", "stderr", "elapsed",
)


class SSHError(RuntimeError):
    """``@ssh`` 在 ``policy="raise"`` 时抛出的统一异常。"""


# --------------------------------------------------------------------------- #
# 目标归一
# --------------------------------------------------------------------------- #

TargetLike = Any  # str（别名或 IP）| dict | ConnectionTarget


def _as_target(target: TargetLike, *, user: Optional[str] = None,
               port: Optional[int] = None, password: Optional[str] = None,
               meta: Optional[dict] = None) -> ConnectionTarget:
    """把 ``str`` / ``dict`` / ``ConnectionTarget`` 统一成 ConnectionTarget。"""
    if isinstance(target, str):
        host = target.strip()
        if not host:
            raise ValueError("target 不能为空")
        resolved = ConnectionTarget(name=host, host=host)
    else:
        resolved = ConnectionTarget.from_value(target)

    changes = {}
    if user:
        changes["user"] = user
    if port:
        changes["port"] = int(port)
    if password is not None:
        changes["password"] = password
    if meta:
        merged = dict(resolved.meta or {})
        merged.update(meta)
        changes["meta"] = merged
    if changes:
        resolved = dataclasses.replace(resolved, **changes)

    # 字符串别名没有显式 user 时，跟随 ~/.ssh/config 的 User（如 s118 的 npu 是 HwHiAiUser）
    if isinstance(target, str) and not user:
        cfg_user = _ssh_config_user(resolved.host)
        if cfg_user and cfg_user != resolved.user:
            resolved = dataclasses.replace(resolved, user=cfg_user)

    problem = resolved.validate()
    if problem:
        raise ValueError(f"target 非法: {problem}")
    return resolved


_SSH_CONFIG_USER_CACHE = {}


def _ssh_config_user(host: str) -> Optional[str]:
    """返回 ssh config 中为该别名显式配置的 User；没有则 None。"""
    if host in _SSH_CONFIG_USER_CACHE:
        return _SSH_CONFIG_USER_CACHE[host]
    value = None
    try:
        import paramiko
        cfg = paramiko.SSHConfig()
        path = os.path.expanduser("~/.ssh/config")
        if os.path.exists(path):
            with open(path, encoding="utf-8", errors="replace") as fh:
                cfg.parse(fh)
            configured = (cfg.lookup(host) or {}).get("user")
            value = str(configured).strip() if configured else None
    except Exception:
        value = None
    _SSH_CONFIG_USER_CACHE[host] = value
    return value


def _looks_like_alias(host: str) -> bool:
    """不含 ``.`` / ``:`` 的主机名视为 ssh 别名（走系统 ssh，跟随 ~/.ssh/config）。"""
    text = str(host or "")
    return bool(text) and "." not in text and ":" not in text


def _resolve_transport(target: ConnectionTarget, transport: str,
                       password: Optional[str], auth: str,
                       keyfile: Optional[str] = None) -> str:
    if transport not in TRANSPORTS:
        raise ValueError(f"transport 只能是 {TRANSPORTS}，收到: {transport}")
    if auth not in AUTHS:
        raise ValueError(f"auth 只能是 {AUTHS}，收到: {auth}")
    if transport != TRANSPORT_AUTO:
        return transport
    # 指定了密钥就必须走 paramiko（系统 ssh 无法接受外部 keyfile）
    if keyfile or auth == AUTH_PASSWORD or password:
        return TRANSPORT_PARAMIKO
    # O1 默认：别名优先系统 ssh（跟随 ~/.ssh/config），裸 IP 走 paramiko
    return TRANSPORT_SYSTEM if _looks_like_alias(target.host) else TRANSPORT_PARAMIKO


# --------------------------------------------------------------------------- #
# Result 组装（与 ResultProcessor.make 同构）
# --------------------------------------------------------------------------- #

_PROCESSOR = ResultProcessor()


def _result(target: ConnectionTarget, cmd: str, *, ok: bool, rc: int,
            error_type: str = "", stdout: str = "", stderr: str = "",
            elapsed: float = 0.0, backend: str) -> dict:
    payload = _PROCESSOR.make(target, cmd, ok, rc, error_type, stdout, stderr, elapsed, backend)
    missing = [key for key in _RESULT_KEYS if key not in payload]
    if missing:  # 契约保护：Result 必须与 ResultProcessor.make 同构
        raise RuntimeError(f"Result 缺少字段: {missing}")
    return payload


def _failure_from_exception(target: ConnectionTarget, cmd: str, exc: Exception,
                            elapsed: float, backend: str) -> dict:
    etype = ERR_OTHER
    try:
        import paramiko  # 局部导入：缺依赖时仍能返回 Result
        # 顺序要紧：TimeoutError 是 OSError 子类，必须先判超时
        if isinstance(exc, (paramiko.AuthenticationException, paramiko.BadAuthenticationType)):
            etype = ERR_AUTH
        elif isinstance(exc, TimeoutError):
            etype = ERR_TIMEOUT
        elif isinstance(exc, paramiko.ssh_exception.NoValidConnectionsError):
            etype = "network"
        elif isinstance(exc, paramiko.SSHException):
            etype = ERR_OTHER
        elif isinstance(exc, (ConnectionRefusedError, OSError)):
            etype = "network"
    except Exception:
        pass
    text = f"{type(exc).__name__}: {exc}"
    return _result(target, cmd, ok=False, rc=255, error_type=etype,
                   stderr=text, elapsed=elapsed, backend=backend)


# --------------------------------------------------------------------------- #
# 两条执行路径
# --------------------------------------------------------------------------- #

def _ssh_connector():
    """构造 SSHOSConnector（不依赖 connection_runner，避开 telnetlib3 等可选依赖）。"""
    from sprinkler.connect.ssh.os import SSHOSConnector
    return SSHOSConnector(args=None, result_processor=ResultProcessor(), run_log=None)


def _paramiko_client(target: ConnectionTarget, *, password: Optional[str],
                     timeout: int, command_timeout: Optional[int] = None,
                     keyfile: Optional[str] = None, jump: Optional[str] = None):
    """按 SSHConnector 的规则建连；显式 keyfile/sock 优先。"""
    import paramiko

    sock = None
    if jump:
        # 经跳板机建隧道：ssh -W <target>:<port> <jump>
        sock = paramiko.ProxyCommand(
            "ssh -o BatchMode=yes -W {}:{} {}".format(target.host, target.port, jump))
    connector = _ssh_connector()
    connector.connect_timeout = timeout
    connector.command_timeout = int(command_timeout or timeout)
    client = paramiko.SSHClient()
    client.set_missing_host_key_policy(paramiko.AutoAddPolicy())
    try:
        connector._connect_paramiko(client, target, paramiko,
                                    password=password or None, key_filename=keyfile,
                                    sock=sock)
    except Exception:
        try:
            client.close()
        except Exception:
            pass
        raise
    return connector, client


def _run_system_with_fallback(target: ConnectionTarget, cmd: str, *, timeout: int,
                              tty: bool, allow_fallback: bool,
                              password: Optional[str],
                              keyfile: Optional[str] = None,
                              command_timeout: Optional[int] = None) -> dict:
    """系统 ssh 执行；auto 且 error_type=config 时回退 paramiko。"""
    payload = _run_via_system(target, cmd, timeout=timeout, tty=tty,
                              command_timeout=command_timeout)
    if not (allow_fallback and not payload["ok"] and payload["error_type"] == ERR_CONFIG):
        return payload

    print(f"[ssh] {target.host} 不在 ssh config 中，自动回退 paramiko", file=sys.stderr)
    fallback = _run_via_paramiko(target, cmd, timeout=timeout, password=password,
                                 keyfile=keyfile, command_timeout=command_timeout)
    if fallback["ok"]:
        return fallback
    # 两条路都失败：保留原始的 config 错误（更能说明根因），但把 paramiko 的失败信息附上
    payload["stderr"] = f"{payload['stderr']}\n[paramiko fallback] {fallback['stderr']}".strip()
    return payload


def _run_via_paramiko(target: ConnectionTarget, cmd: str, *, timeout: int,
                      password: Optional[str], elapsed_offset: float = 0.0,
                      keyfile: Optional[str] = None,
                      command_timeout: Optional[int] = None,
                      tty: bool = False, jump: Optional[str] = None) -> dict:
    started = time.time()
    connector = None
    client = None
    try:
        connector, client = _paramiko_client(target, password=password, timeout=timeout,
                                             command_timeout=command_timeout,
                                             keyfile=keyfile, jump=jump)
        payload = connector._run_paramiko_command(client, target, cmd, tty=tty)
        payload["backend"] = _BACKEND_PARAMIKO  # 统一 API 命名（connector 内部叫 paramiko）
        return payload
    except Exception as exc:
        return _failure_from_exception(target, cmd, exc,
                                       time.time() - started + elapsed_offset,
                                       backend=_BACKEND_PARAMIKO)
    finally:
        if client is not None:
            try:
                client.close()
            except Exception:
                pass


def _system_argv(target: ConnectionTarget, cmd: str, *, timeout: int, tty: bool) -> List[str]:
    argv = ["ssh"]
    if tty:
        argv.append("-tt")
    argv.extend(SYSTEM_SSH_OPTIONS)
    argv.extend(["-o", f"ConnectTimeout={max(1, min(timeout, 30))}"])
    destination = f"{target.user}@{target.host}" if target.user else target.host
    argv.extend([destination, cmd])
    return argv


def _run_via_system(target: ConnectionTarget, cmd: str, *, timeout: int, tty: bool,
                    command_timeout: Optional[int] = None) -> dict:
    started = time.time()
    timeout = int(timeout)
    cmd_timeout = int(command_timeout or timeout)
    argv = _system_argv(target, cmd, timeout=timeout, tty=tty)
    try:
        done = subprocess.run(
            argv, stdin=subprocess.DEVNULL, capture_output=True, text=True,
            encoding="utf-8", errors="replace", timeout=cmd_timeout + 2,
        )
    except FileNotFoundError:
        return _result(target, cmd, ok=False, rc=127, error_type=ERR_DEPENDENCY,
                       stderr="未找到 ssh 可执行文件", elapsed=time.time() - started,
                       backend=_BACKEND_SYSTEM)
    except subprocess.TimeoutExpired:
        return _result(target, cmd, ok=False, rc=124, error_type=ERR_TIMEOUT,
                       stderr=f"命令超时（{cmd_timeout + 2}s）", elapsed=time.time() - started,
                       backend=_BACKEND_SYSTEM)
    except OSError as exc:
        return _result(target, cmd, ok=False, rc=127, error_type=ERR_DEPENDENCY,
                       stderr=str(exc), elapsed=time.time() - started, backend=_BACKEND_SYSTEM)

    stderr = done.stderr or ""
    ok = done.returncode == 0
    return _result(target, cmd, ok=ok, rc=done.returncode,
                   error_type=ERR_NONE if ok else (classify_ssh_error(stderr, done.returncode)
                                                   if done.returncode == 255 else "command"),
                   stdout=done.stdout or "", stderr=stderr,
                   elapsed=time.time() - started, backend=_BACKEND_SYSTEM)


# --------------------------------------------------------------------------- #
# Session：复用同一连接跑多条命令
# --------------------------------------------------------------------------- #

class Session:
    """一个目标上的 SSH 会话；paramiko 复用连接，system 每条新起 ssh。"""

    def __init__(self, target: TargetLike, *, transport: str = TRANSPORT_AUTO,
                 auth: str = AUTH_AUTO, user: Optional[str] = None,
                 port: Optional[int] = None, password: Optional[str] = None,
                 keyfile: Optional[str] = None, timeout: int = DEFAULT_TIMEOUT,
                 command_timeout: Optional[int] = None,
                 tty: bool = False, jump: Optional[str] = None) -> None:
        self.target = _as_target(target, user=user, port=port, password=password)
        # 目标本身携带的密码也要参与 transport 判定（dict / ConnectionTarget 场景）
        self.password = password or self.target.password or None
        self.keyfile = keyfile
        self.transport = _resolve_transport(self.target, transport, self.password, auth, keyfile)
        self.timeout = int(timeout)
        self.command_timeout = int(command_timeout or self.timeout)
        self.tty = bool(tty)
        self.jump = jump
        if jump:
            self.transport = TRANSPORT_PARAMIKO
        self.allow_fallback = (transport == TRANSPORT_AUTO)
        self._connector = None
        self._client = None
        if self.transport == TRANSPORT_PARAMIKO:
            self._connector, self._client = _paramiko_client(
                self.target, password=self.password, timeout=self.timeout,
                command_timeout=self.command_timeout, keyfile=self.keyfile,
                jump=self.jump)

    # -- 命令 ---------------------------------------------------------------
    def run(self, cmd: str, timeout: Optional[int] = None,
            tty: Optional[bool] = None) -> dict:
        if not str(cmd or "").strip():
            raise ValueError("cmd 不能为空")
        use_tty = self.tty if tty is None else bool(tty)
        if self.transport == TRANSPORT_PARAMIKO:
            if self._client is None or self._connector is None:
                raise SSHError("会话已关闭")
            try:
                payload = self._connector._run_paramiko_command(
                    self._client, self.target, cmd, timeout=timeout, tty=use_tty)
                payload["backend"] = _BACKEND_PARAMIKO
                return payload
            except Exception as exc:
                return _failure_from_exception(self.target, cmd, exc, 0.0, "ssh_paramiko")
        return _run_system_with_fallback(
            self.target, cmd, timeout=self.timeout, tty=use_tty,
            allow_fallback=self.allow_fallback, password=self.password,
            keyfile=self.keyfile, command_timeout=timeout or self.command_timeout)


    # -- 生命周期 -----------------------------------------------------------
    def close(self) -> None:
        client, self._client = self._client, None
        if client is not None:
            try:
                client.close()
            except Exception:
                pass

    def __enter__(self) -> "Session":
        return self

    def __exit__(self, *exc_info) -> None:
        self.close()


# --------------------------------------------------------------------------- #
# 能力层入口
# --------------------------------------------------------------------------- #

def probe(alias: str, timeout: int = _probe.DEFAULT_PROBE_TIMEOUT) -> Tuple[bool, str]:
    """免密探测（等价 ``utils.ssh_probe.probe_ssh``）。"""
    return _probe.probe_ssh(alias, timeout)


def run(target: TargetLike, cmd: str, *, transport: str = TRANSPORT_AUTO,
        auth: str = AUTH_AUTO, user: Optional[str] = None,
        port: Optional[int] = None, password: Optional[str] = None,
        keyfile: Optional[str] = None, timeout: int = DEFAULT_TIMEOUT,
        command_timeout: Optional[int] = None,
        tty: bool = False, jump: Optional[str] = None) -> dict:
    """在单个目标上执行一条命令，返回 Result。"""
    if not str(cmd or "").strip():
        raise ValueError("cmd 不能为空")
    t = _as_target(target, user=user, port=port, password=password,
                   meta={"jump": jump} if jump else None)
    effective_password = password or t.password or None
    resolved = _resolve_transport(t, transport, effective_password, auth, keyfile)
    if jump and resolved != TRANSPORT_PARAMIKO:
        resolved = TRANSPORT_PARAMIKO
    if resolved == TRANSPORT_PARAMIKO:
        return _run_via_paramiko(t, cmd, timeout=timeout, password=effective_password,
                                 keyfile=keyfile, command_timeout=command_timeout,
                                 tty=tty, jump=jump)
    return _run_system_with_fallback(
        t, cmd, timeout=timeout, tty=tty,
        allow_fallback=(transport == TRANSPORT_AUTO), password=effective_password,
        keyfile=keyfile, command_timeout=command_timeout)


def _normalize_commands(cmds) -> List[str]:
    if isinstance(cmds, str):
        items = [cmds]
    else:
        items = list(cmds or [])
    out = [str(c).strip() for c in items if str(c or "").strip()]
    if not out:
        raise ValueError("cmds 不能为空")
    return out


def _run_sequence(target: ConnectionTarget, cmds: Sequence[str], *, timeout: int,
                  transport: str, password: Optional[str], tty: bool,
                  jump: Optional[str], keyfile: Optional[str] = None,
                  command_timeout: Optional[int] = None) -> List[dict]:
    effective_password = password or target.password or None
    resolved = _resolve_transport(target, transport, effective_password, AUTH_AUTO, keyfile)
    if jump and resolved != TRANSPORT_PARAMIKO:
        resolved = TRANSPORT_PARAMIKO
    if resolved == TRANSPORT_SYSTEM:
        return [_run_system_with_fallback(
                    target, c, timeout=timeout, tty=tty,
                    allow_fallback=(transport == TRANSPORT_AUTO), password=effective_password,
                    keyfile=keyfile, command_timeout=command_timeout)
                for c in cmds]

    started = time.time()
    try:
        session = Session(target, transport=TRANSPORT_PARAMIKO, password=effective_password,
                          keyfile=keyfile, timeout=timeout, command_timeout=command_timeout,
                          tty=tty, jump=jump)
    except Exception as exc:
        return [_failure_from_exception(target, c, exc, time.time() - started, "ssh_paramiko")
                for c in cmds]
    try:
        return [session.run(c, tty=tty) for c in cmds]
    finally:
        session.close()


def run_many(targets: Iterable[TargetLike], cmds, *, workers: int = DEFAULT_WORKERS,
             partial: bool = True, transport: str = TRANSPORT_AUTO,
             auth: str = AUTH_AUTO, user: Optional[str] = None,
             port: Optional[int] = None, password: Optional[str] = None,
             keyfile: Optional[str] = None, timeout: int = DEFAULT_TIMEOUT,
             command_timeout: Optional[int] = None,
             tty: bool = False, jump: Optional[str] = None) -> List[dict]:
    """对多目标执行同一命令集合，返回扁平 list[Result]。"""
    if auth not in AUTHS:
        raise ValueError(f"auth 只能是 {AUTHS}，收到: {auth}")
    command_list = _normalize_commands(cmds)
    target_list = [_as_target(t, user=user, port=port, password=password,
                              meta={"jump": jump} if jump else None)
                   for t in list(targets or [])]
    if not target_list:
        raise ValueError("targets 不能为空")

    def work(t: ConnectionTarget) -> List[dict]:
        return _run_sequence(t, command_list, timeout=timeout, transport=transport,
                             password=password, tty=tty, jump=jump,
                             keyfile=keyfile, command_timeout=command_timeout)

    max_workers = max(1, min(int(workers or 1), len(target_list)))
    with ThreadPoolExecutor(max_workers=max_workers) as pool:
        batches = list(pool.map(work, target_list))

    if not partial:
        for target, batch in zip(target_list, batches):
            if batch and all(not r["ok"] for r in batch):
                raise SSHError(
                    f"{target.host} 全部命令失败："
                    f"{batch[0]['error_type'] or 'unknown'} {batch[0]['stderr'][:120]}")
    return [item for batch in batches for item in batch]


def argv(eid: str, cmd: str, *, tty: bool = True,
         options: Optional[str] = None) -> List[str]:
    """生成 ``ssh`` argv（给必须自己 ``subprocess`` 的场景）。"""
    base = npu_ssh_argv(eid, cmd, tty=tty)
    if not options:
        return base
    return ["ssh", *shlex.split(options), *base[1:]]


# --------------------------------------------------------------------------- #
# 对外单例
# --------------------------------------------------------------------------- #

class _SSH:
    """能力层统一门面。"""

    probe = staticmethod(probe)
    run = staticmethod(run)
    run_many = staticmethod(run_many)
    argv = staticmethod(argv)
    session = staticmethod(lambda target, **kw: Session(target, **kw))
    Session = Session
    Error = SSHError


ssh = _SSH()
