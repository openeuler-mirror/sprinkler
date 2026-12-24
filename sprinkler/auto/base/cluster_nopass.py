"""
集群SSH免密配置模块
通过 -sp/-ca/-node 解析目标节点IP，直接批量完成SSH免密配置
支持 -node "IP;user;password" 格式直接读取密码
配置范围：默认仅当前机器 <-> 各目标节点双向免密；加 -all-p2p 时再配置目标节点之间两两互信

运行环境：隔离/可信管理网，Paramiko 不启用 known_hosts 主机校验。
"""
import base64
import getpass
import os
import re
import shlex
import shutil
import socket
import struct
import subprocess
import sys
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path
from threading import Lock
from typing import Any, NamedTuple

from sprinkler.concurrency import run_parallel

try:
    import paramiko
except ImportError:
    paramiko = None

from sprinkler.base.log import RunLog
from sprinkler.cli_adapter import request_from_args
from sprinkler.connect.targets import TargetContext
from sprinkler.execution import RunResult, register_feature, run_feature
from sprinkler.utils.password_prompt import is_noninteractive
from sprinkler.utils.ssh_probe import SSH_PROBE_OPTIONS, last_line


@dataclass
class NodeCred:
    host: str
    user: str
    password: str
    port: int = 22


class NodeResult(NamedTuple):
    forward_ok: bool
    processed: bool
    reverse_ok: bool
    remote_key: str


class VerifyResult(NamedTuple):
    forward_ok: bool
    reverse_ok: bool
    mutual_pass: int
    mutual_total: int
    default_ssh_ok: bool = True

    @property
    def ok(self) -> bool:
        return (self.forward_ok and self.reverse_ok
                and self.mutual_pass == self.mutual_total
                and self.default_ssh_ok)


local_key_lock = Lock()


def _run_parallel(items: list, func, max_workers: int) -> list:
    """并发执行 func(idx, item)，按输入顺序返回结果。"""
    return run_parallel(
        list(enumerate(items, 1)), lambda pair: func(pair[0], pair[1]),
        workers=max_workers, label="cluster-nopass")


def _check_paramiko_installed(run_log: RunLog) -> bool:
    if paramiko:
        return True
    run_log.fail("paramiko未安装，请执行: pip install paramiko")
    return False


def _resolve_targets(args: Any) -> list[NodeCred]:
    request_nodes = getattr(args, "_request_nodes", None)
    if request_nodes is not None:
        result = []
        seen = set()
        for node in request_nodes:
            if not node.host or not _validate_ip(node.host):
                continue
            if (node.host, node.port, node.user) in seen:
                continue
            seen.add((node.host, node.port, node.user))
            result.append(node)
        if not result:
            raise ValueError("未解析到任何目标IP")
        return result

    try:
        targets = TargetContext(args).get_targets("cpu_os")
    except FileNotFoundError as exc:
        raise ValueError(f"配置文件未找到: {exc}")
    except ValueError as exc:
        raise ValueError(f"参数解析错误: {exc}")

    result = []
    seen = set()
    for t in targets:
        if not t.host or not _validate_ip(t.host):
            continue
        cred = NodeCred(host=t.host, user=t.user or "root", password=t.password or "",
                        port=t.port)
        if (cred.host, cred.port, cred.user) in seen:
            continue
        seen.add((cred.host, cred.port, cred.user))
        result.append(cred)

    if not result:
        raise ValueError("未解析到任何目标IP")

    return result


def _validate_ip(ip: str) -> bool:
    pattern = r"^[0-9]{1,3}\.[0-9]{1,3}\.[0-9]{1,3}\.[0-9]{1,3}$"
    return bool(re.match(pattern, ip))


def _derive_public_key(priv_path: Path) -> tuple[str, str]:
    """从私钥导出真实公钥，避免直接信任可能陈旧/污染的 .pub 文件。"""
    try:
        proc = subprocess.run(["ssh-keygen", "-y", "-f", str(priv_path)],
                              capture_output=True, text=True, timeout=10,
                              stdin=subprocess.DEVNULL)
    except Exception as exc:
        return "", str(exc)
    out = proc.stdout.strip()
    if proc.returncode != 0 or not out:
        err = (proc.stderr or f"rc={proc.returncode}").strip()
        return "", err
    return _normalize_public_key(out)


def _key_fingerprint(pub_key: str) -> str:
    try:
        proc = subprocess.run(["ssh-keygen", "-lf", "-"], input=pub_key + "\n",
                              capture_output=True, text=True, timeout=10)
        if proc.returncode == 0:
            fields = proc.stdout.split()
            if len(fields) >= 2:
                return fields[1]
    except Exception:
        pass
    return "未知"


VALID_KEY_TYPES = (
    "ssh-rsa",
    "ssh-dss",
    "ssh-ed25519",
    "ecdsa-sha2-nistp256",
    "ecdsa-sha2-nistp384",
    "ecdsa-sha2-nistp521",
    "sk-ssh-ed25519@openssh.com",
    "sk-ecdsa-sha2-nistp256@openssh.com",
)
_KEY_TYPE_RE = re.compile(r"^(?:%s)$" % "|".join(re.escape(t) for t in VALID_KEY_TYPES))


def _normalize_public_key(pub_key: str) -> tuple[str, str]:
    """校验并规范化单条 OpenSSH 公钥；返回 (公钥, 错误)。"""
    lines = [line.strip() for line in str(pub_key or "").splitlines() if line.strip()]
    if len(lines) != 1:
        return "", f"公钥格式非法: 期望单行，实际 {len(lines)} 行"
    parts = lines[0].split()
    if len(parts) < 2:
        return "", "公钥格式非法: 缺少类型或内容"
    key_type, key_blob = parts[0], parts[1]
    if not _KEY_TYPE_RE.match(key_type):
        return "", f"公钥类型不支持: {key_type}"
    try:
        raw = base64.b64decode(key_blob, validate=True)
    except Exception:
        return "", "公钥内容不是合法 base64"
    if len(raw) < 4:
        return "", "公钥内容长度异常"
    type_len = struct.unpack(">I", raw[:4])[0]
    if type_len <= 0 or type_len > len(raw) - 4:
        return "", "公钥内容长度异常"
    embedded_type = raw[4:4 + type_len].decode("ascii", errors="replace")
    if embedded_type != key_type:
        return "", "公钥内容与类型不匹配"
    normalized = f"{key_type} {key_blob}"
    if len(parts) > 2:
        normalized += " " + " ".join(parts[2:])
    return normalized, ""


def _authorized_key_identity(line: str) -> tuple[str, str] | None:
    """从 authorized_keys 行中提取 (类型, base64)；忽略 options 和 comment。"""
    parts = str(line or "").strip().split()
    for index, part in enumerate(parts):
        if _KEY_TYPE_RE.match(part) and index + 1 < len(parts):
            return part, parts[index + 1]
    return None


def _authorized_keys_has_key(content: str, key: str) -> bool:
    """按 [type, key] 判断 authorized_keys 是否已存在该公钥，保留已有条目的限制。"""
    identity = _authorized_key_identity(key)
    if identity is None:
        return False
    return any(_authorized_key_identity(line) == identity for line in content.splitlines())


def _check_ssh_pub_file(pub_path: Path, derived: str, fingerprint: str,
                        run_log: RunLog, fix_pub: bool) -> None:
    """检查 id_rsa.pub 与私钥是否一致；默认只告警，fix_pub 时备份后修复。"""
    try:
        raw = pub_path.read_text(encoding="utf-8", errors="replace") if pub_path.exists() else ""
    except OSError as exc:
        run_log.fail(f"[WARN] 读取 {pub_path} 失败: {exc}")
        return

    lines = [line.strip() for line in raw.splitlines() if line.strip()]
    if not lines:
        try:
            pub_path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            pub_path.write_text(derived + "\n", encoding="utf-8")
            os.chmod(pub_path, 0o600)
            run_log.ok(f"[INFO] 已补齐 {pub_path}（私钥指纹 {fingerprint}）")
        except OSError as exc:
            run_log.fail(f"[WARN] {pub_path} 缺失且无法写入: {exc}")
        return
    # 公钥相同、仅 comment 不同不算异常，按指纹判定。
    first_fp = _key_fingerprint(lines[0])
    same_key = lines[0] == derived or (first_fp != "未知" and first_fp == fingerprint)
    if len(lines) == 1 and same_key:
        return

    problems = []
    if len(lines) > 1:
        problems.append(f"包含 {len(lines)} 行公钥")
    if not same_key:
        problems.append(f"首行指纹 {first_fp} 与私钥指纹 {fingerprint} 不一致")
    detail = "；".join(problems)

    if fix_pub:
        backup = Path(f"{pub_path}.bak.{time.strftime('%Y%m%d_%H%M%S')}")
        try:
            shutil.copy2(pub_path, backup)
            pub_path.write_text(derived + "\n", encoding="utf-8")
            os.chmod(pub_path, 0o600)
            run_log.ok(f"[FIX] {pub_path} 已修复（{detail}），备份: {backup}")
        except OSError as exc:
            run_log.fail(f"[WARN] 修复 {pub_path} 失败: {exc}")
        return

    run_log.fail(
        f"[WARN] {pub_path} 异常（{detail}），普通 ssh 可能无法免密；"
        f"可加 -fix-pub 自动修复（先备份），或执行 "
        f"ssh-keygen -y -f {pub_path.with_suffix('')} > {pub_path}")


def _prepare_local_key(ssh_dir: Path, run_log: RunLog, fix_pub: bool = False) -> str:
    ssh_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
    priv_key = ssh_dir / "id_rsa"
    pub_key = ssh_dir / "id_rsa.pub"

    if not priv_key.exists():
        if (ssh_dir / "id_ed25519").exists():
            run_log.info("[INFO] 检测到 id_ed25519，但本工具仅维护 id_rsa；将生成 id_rsa 密钥对")
        run_log.info("[INFO] 生成SSH密钥对...")
        try:
            proc = subprocess.run(
                ["ssh-keygen", "-t", "rsa", "-b", "2048", "-f", str(priv_key), "-N", ""],
                capture_output=True, timeout=30, stdin=subprocess.DEVNULL)
        except Exception as exc:
            run_log.fail(f"密钥对生成失败: {exc}")
            raise RuntimeError("密钥对生成失败") from exc
        if proc.returncode != 0:
            err = proc.stderr.decode("utf-8", errors="replace").strip()
            run_log.fail(f"密钥对生成失败: {err or f'rc={proc.returncode}'}")
            raise RuntimeError("密钥对生成失败")
        run_log.ok("[OK]   密钥对生成完成")

    derived, err = _derive_public_key(priv_key)
    if not derived:
        run_log.fail(f"无法从私钥导出公钥: {err}")
        raise RuntimeError("无法从私钥导出公钥")

    fingerprint = _key_fingerprint(derived)
    run_log.detail(f"本机私钥 {priv_key}（指纹 {fingerprint}）")
    _check_ssh_pub_file(pub_key, derived, fingerprint, run_log, fix_pub)
    return derived


REMOTE_PUBKEY_CMD = (
    "mkdir -p ~/.ssh && chmod 700 ~/.ssh && "
    "if [ ! -f ~/.ssh/id_rsa ]; then "
    "ssh-keygen -t rsa -b 2048 -f ~/.ssh/id_rsa -N '' >/dev/null 2>&1; fi; "
    "ssh-keygen -y -f ~/.ssh/id_rsa </dev/null"
)

# 锁 + 临时文件原子更新 authorized_keys；新增条目回显 ADDED <序号>。
APPEND_KEYS_CMD = (
    "added=0; idx=0; "
    "umask 077; "
    'mkdir -p "$HOME/.ssh" && chmod 700 "$HOME/.ssh" || exit 1; '
    'touch "$HOME/.ssh/authorized_keys" && chmod 600 "$HOME/.ssh/authorized_keys" || exit 1; '
    "if command -v flock >/dev/null 2>&1; then "
    'exec 9>"$HOME/.ssh/.authorized_keys.lock" || exit 1; flock 9 || exit 1; fi; '
    'tmp=$(mktemp "$HOME/.ssh/.authorized_keys.XXXXXX") || exit 1; '
    "trap 'rm -f \"$tmp\"' EXIT HUP INT TERM; "
    'cp "$HOME/.ssh/authorized_keys" "$tmp" || exit 1; '
    "while IFS= read -r key; do "
    "idx=$((idx + 1)); "
    'if [ -n "$key" ] && ! grep -qF -- "$key" "$tmp" 2>/dev/null; then '
    "printf '%s\\n' \"$key\" >> \"$tmp\"; echo \"ADDED $idx\"; added=$((added + 1)); fi; "
    "done; "
    'chmod 600 "$tmp" || exit 1; '
    'mv -f "$tmp" "$HOME/.ssh/authorized_keys" || exit 1; '
    "trap - EXIT HUP INT TERM; "
    'echo "added=$added"'
)


def _open_ssh(cred: NodeCred, use_password: bool = False):
    client = paramiko.SSHClient()
    client.set_missing_host_key_policy(paramiko.AutoAddPolicy())
    try:
        client.connect(
            hostname=cred.host,
            port=cred.port,
            username=cred.user,
            password=cred.password if use_password else None,
            timeout=10,
            auth_timeout=10,
            look_for_keys=not use_password,
            allow_agent=not use_password,
        )
    except Exception:
        client.close()
        raise
    return client


def _open_ssh_key_or_password(cred: NodeCred) -> tuple[Any, bool]:
    """优先密钥登录，不被接受时退回节点密码；返回 (client, 是否用了密码)。"""
    try:
        return _open_ssh(cred), False
    except (paramiko.AuthenticationException, paramiko.PasswordRequiredException):
        if not cred.password:
            raise
        return _open_ssh(cred, use_password=True), True


def _format_ssh_error(exc: Exception) -> str:
    if paramiko and isinstance(exc, paramiko.AuthenticationException):
        return "密码错误"
    text = str(exc).lower()
    if isinstance(exc, socket.timeout) or "timeout" in text or "timed out" in text:
        return "连接超时"
    if "refused" in text:
        return "连接被拒绝(SSH服务未启动)"
    if "no route" in text:
        return "网络不可达"
    return f"SSH错误: {exc}"


def _exec_with_stdin(client, cmd: str, lines: list[str], timeout: int) -> tuple[int, str, str]:
    """执行命令并把 lines 写入远端 stdin，返回 (返回码, stdout, stderr)。"""
    stdin, stdout, stderr = client.exec_command(cmd, timeout=timeout)
    stdin.write("\n".join(lines) + "\n")
    stdin.channel.shutdown_write()
    out = stdout.read().decode("utf-8", errors="replace")
    err = stderr.read().decode("utf-8", errors="replace").strip()
    return stdout.channel.recv_exit_status(), out, err


def _read_remote_pubkey(client) -> tuple[str, str]:
    """在已建立的连接上确保并读取远端公钥；失败时返回空公钥和原因。"""
    try:
        _, stdout, stderr = client.exec_command(REMOTE_PUBKEY_CMD, timeout=15)
        out = stdout.read().decode("utf-8", errors="replace").strip()
        err = stderr.read().decode("utf-8", errors="replace").strip()
        rc = stdout.channel.recv_exit_status()
    except Exception as exc:
        return "", f"读取公钥失败: {exc}"
    if rc != 0 or not out:
        return "", err or f"读取公钥失败(rc={rc})"
    return _normalize_public_key(out)


def _append_keys(client, keys: list[str], timeout: int = 30) -> tuple[bool, str, str]:
    """校验并写入远端 authorized_keys；返回 (ok, stdout, stderr)。"""
    normalized = []
    for key in keys:
        value, key_err = _normalize_public_key(key)
        if key_err:
            return False, "", f"公钥校验失败: {key_err}"
        normalized.append(value)
    try:
        rc, out, err = _exec_with_stdin(client, APPEND_KEYS_CMD, normalized, timeout=timeout)
    except Exception as exc:
        return False, "", f"写入公钥失败: {exc}"
    if rc != 0:
        return False, out, f"写入公钥失败: {err or f'rc={rc}'}"
    return True, out, ""


def _default_ssh_check(host: str, user: str, timeout: int = 10,
                       port: int = 22) -> tuple[bool, str, bool]:
    """用系统 ssh 的默认密钥集合复核免密；返回 (通过, 详情, 是否可执行)。

    使用 -F none 忽略 ~/.ssh/config，不读写 known_hosts，避免误判或修改用户信任配置。
    """
    cmd = [
        "ssh", "-F", "none", *SSH_PROBE_OPTIONS,
        "-o", "ConnectTimeout=5",
        "-p", str(port),
        f"{user}@{host}", "true",
    ]
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True,
                              timeout=timeout, stdin=subprocess.DEVNULL)
    except FileNotFoundError:
        return False, "未找到系统 ssh 客户端", False
    except subprocess.TimeoutExpired:
        return False, "超时", True
    except OSError as exc:
        return False, str(exc), False
    if proc.returncode == 0:
        return True, "", True
    detail = last_line(proc.stderr) or last_line(proc.stdout) or f"rc={proc.returncode}"
    return False, detail, True


def _install_key_locally(pub_key: str, authorized_keys_path: Path | None = None) -> tuple[bool, str]:
    """把目标节点公钥原子写入本机 authorized_keys。返回 (是否新增, 错误)。"""
    key, key_err = _normalize_public_key(pub_key)
    if key_err:
        return False, f"公钥校验失败: {key_err}"
    path = Path(authorized_keys_path) if authorized_keys_path else Path.home() / ".ssh" / "authorized_keys"
    try:
        with local_key_lock:
            if path.is_symlink():
                path = path.resolve()
            path.parent.mkdir(mode=0o700, exist_ok=True)
            existing = path.read_text(encoding="utf-8", errors="replace") if path.exists() else ""
            if _authorized_keys_has_key(existing, key):
                return False, ""
            content = existing
            if content and not content.endswith("\n"):
                content += "\n"
            content += key + "\n"
            fd, tmp_name = tempfile.mkstemp(prefix=".authorized_keys.", dir=str(path.parent))
            try:
                with os.fdopen(fd, "w", encoding="utf-8") as handle:
                    handle.write(content)
                    handle.flush()
                    os.fsync(handle.fileno())
                os.chmod(tmp_name, 0o600)
                os.replace(tmp_name, path)
            finally:
                if os.path.exists(tmp_name):
                    os.unlink(tmp_name)
        return True, ""
    except OSError as exc:
        return False, f"写入本机 authorized_keys 失败: {exc}"


def _local_ip_towards(host: str) -> str:
    """取本机到目标节点所用的源 IP（UDP connect 只查路由，不发包）。"""
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
            sock.connect((host, 22))
            return sock.getsockname()[0]
    except OSError:
        return ""


def _password_shell_warning(cred: NodeCred, node_text: str) -> str:
    """-node 单 IP 场景下，密码含 $ 时可能已被调用方 shell 展开。"""
    if not node_text or ";" not in node_text:
        return ""
    parts = node_text.split(";")
    if len(parts) < 3 or "," in parts[0]:
        return ""
    if "$" in parts[2].strip() and "$" not in cred.password:
        return "密码可能被shell解释，请使用单引号包裹参数"
    return ""


def _interactive_available() -> bool:
    """判断能否交互式输入密码（与 getpass 的平台行为一致）。"""
    if is_noninteractive():
        return False
    if os.name == "nt":
        return bool(getattr(sys.stdin, "isatty", lambda: False)())
    try:
        with open("/dev/tty", "r"):
            return True
    except OSError:
        return False


def _key_auth_works(node: NodeCred) -> bool:
    try:
        client = _open_ssh(node)
    except Exception:
        return False
    client.close()
    return True


def _fill_passwords(nodes: list[NodeCred], run_log: RunLog) -> bool:
    """先尝试密钥/agent 认证，只为无法用密钥登录的节点获取统一密码。"""
    missing = [node for node in nodes if not node.password]
    if not missing:
        return True
    if not _interactive_available():
        # MCP/非交互调用可能只配置了密钥或 SSH agent，交给后续认证流程尝试。
        return True
    key_ok = run_parallel(
        missing, _key_auth_works, workers=min(len(missing), 8),
        label="nopass-key-check")
    need = [node for node, ok in zip(missing, key_ok) if not ok]
    if not need:
        return True
    prompt = ("请输入所有服务器的统一密码: " if len(need) == len(nodes)
              else "部分节点缺少密码，请输入统一密码（已有密码的节点将使用其自身密码）: ")
    password = getpass.getpass(prompt)
    print()
    for node in need:
        node.password = password
    return True


def _configure_reverse(remote_key: str, key_err: str, cred: NodeCred,
                       local_ip: str, run_log: RunLog) -> bool:
    route = f"{cred.host} -> {local_ip}"
    if not remote_key:
        run_log.log("FAIL", f"{route} 配置失败 [{key_err or '公钥为空'}]")
        return False
    added, err_msg = _install_key_locally(remote_key)
    if err_msg:
        run_log.log("FAIL", f"{route} 配置失败 [{err_msg}]")
        return False
    run_log.log("PASS", f"{route} {'配置成功' if added else '已配置'}")
    return True


def _process_ip(cred: NodeCred, local_public_key: str, node_text: str,
                run_log: RunLog) -> NodeResult:
    """配置本机与单个节点的双向免密，返回节点公钥供两两互配使用。"""
    local_ip = _local_ip_towards(cred.host) or "本机"
    route = f"{local_ip} -> {cred.host}"
    warning = _password_shell_warning(cred, node_text)
    if warning:
        run_log.log("FAIL", f"{route} 配置失败 [{warning}]")
        return NodeResult(False, True, False, "")

    client = None
    used_password = False
    try:
        client, used_password = _open_ssh_key_or_password(cred)
        if used_password:
            ok, _, err_msg = _append_keys(client, [local_public_key], timeout=15)
            if not ok:
                run_log.log("FAIL", f"{route} 配置失败 [{err_msg}]")
                return NodeResult(False, True, False, "")
            run_log.log("PASS", f"{route} 配置成功")
        else:
            run_log.log("PASS", f"{route} 已配置")

        remote_key, key_err = _read_remote_pubkey(client)
    except Exception as exc:
        err_msg = _format_ssh_error(exc)
        run_log.log("FAIL", f"{route} 配置失败 [{err_msg}]")
        return NodeResult(False, True, False, "")
    finally:
        if client:
            client.close()

    reverse_ok = _configure_reverse(remote_key, key_err, cred, local_ip, run_log)
    return NodeResult(True, used_password, reverse_ok, remote_key)


def _install_peer_keys(cred: NodeCred, peers: list[tuple[str, str]],
                       run_log: RunLog) -> bool:
    """把 peers 的公钥写入该节点；peers 为 (公钥, 来源节点IP)，逐对打印结果。"""
    if not peers:
        run_log.log("INFO", f"{cred.host} 互配配置跳过（无可用对端公钥）")
        return True

    key_groups: dict[str, list[str]] = {}
    for key, host in peers:
        key_groups.setdefault(key, []).append(host)
    keys = list(key_groups)

    def report(level: str, status: str, reason: str = ""):
        suffix = f" [{reason}]" if reason else ""
        for key in keys:
            for host in key_groups[key]:
                run_log.log(level, f"{host} -> {cred.host} {status}{suffix}")

    client = None
    try:
        client, _ = _open_ssh_key_or_password(cred)
        ok, out, err = _append_keys(client, keys, timeout=30)
        if not ok:
            report("FAIL", "配置失败", err)
            return False
        added_idx = {int(m) for m in re.findall(r"ADDED (\d+)", out)}
        for pos, key in enumerate(keys, 1):
            status = "配置成功" if pos in added_idx else "已配置"
            for host in key_groups[key]:
                run_log.log("PASS", f"{host} -> {cred.host} {status}")
        return True
    except paramiko.AuthenticationException:
        report("FAIL", "配置失败", "认证失败")
        return False
    except Exception as exc:
        report("FAIL", "配置失败", str(exc))
        return False
    finally:
        if client:
            client.close()


def _build_verify_script(local_user: str, local_ip: str,
                         peers: list[tuple[str, str, int, int]]) -> str:
    """生成在节点上执行的免密验证脚本，输出 `OK|FAIL <标记>`。"""
    ssh = ("ssh -n -o BatchMode=yes -o StrictHostKeyChecking=no "
           "-o UserKnownHostsFile=/dev/null -o PreferredAuthentications=publickey "
           "-o ConnectTimeout=5 -o LogLevel=ERROR")
    parts = [
        "check() {",
        f'if {ssh} -p "$3" "$1@$2" true >/dev/null 2>&1; then echo "OK $4"; '
        'else echo "FAIL $4"; fi;',
        "};",
    ]
    if local_ip:
        parts.append(
            f"check {shlex.quote(local_user)} {shlex.quote(local_ip)} 22 reverse;")
    else:
        parts.append('echo "FAIL reverse";')
    for user, host, port, peer_idx in peers:
        parts.append(
            f"check {shlex.quote(user)} {shlex.quote(host)} {int(port)} peer:{peer_idx};")
    return " ".join(parts)


def _verify_node(cred: NodeCred, peers: list[tuple[str, str, int, int]],
                 run_log: RunLog) -> VerifyResult:
    """用真实 SSH 登录验证单个节点：本机→节点、节点→本机、节点→其它节点。"""
    local_ip_raw = _local_ip_towards(cred.host)
    local_ip = local_ip_raw or "本机"
    client = None
    try:
        try:
            client = _open_ssh(cred)
        except Exception as exc:
            run_log.log("FAIL",
                       f"{local_ip} -> {cred.host} 验证失败 [{_format_ssh_error(exc)}]")
            return VerifyResult(False, False, 0, len(peers))
        run_log.log("PASS", f"{local_ip} -> {cred.host} 验证成功")

        script = _build_verify_script(getpass.getuser(), local_ip_raw, peers)
        _, stdout, stderr = client.exec_command(
            script, timeout=15 + 5 * (len(peers) + 1))
        out = stdout.read().decode("utf-8", errors="replace")
        err = stderr.read().decode("utf-8", errors="replace").strip()
        rc = stdout.channel.recv_exit_status()
        if rc != 0:
            raise RuntimeError(f"验证脚本返回 {rc}{': ' + err if err else ''}")
    except Exception as exc:
        run_log.log("FAIL", f"{cred.host} 验证失败 [{exc}]")
        return VerifyResult(True, False, 0, len(peers))
    finally:
        if client:
            client.close()

    results = {}
    for line in out.splitlines():
        fields = line.split()
        if len(fields) == 2 and fields[0] in ("OK", "FAIL"):
            results[fields[1]] = fields[0] == "OK"

    reverse_ok = results.get("reverse", False)
    run_log.log("PASS" if reverse_ok else "FAIL",
               f"{cred.host} -> {local_ip} {'验证成功' if reverse_ok else '验证失败'}")

    mutual_pass = 0
    for _user, host, _port, peer_idx in peers:
        ok = results.get(f"peer:{peer_idx}", False)
        mutual_pass += ok
        run_log.log("PASS" if ok else "FAIL",
                   f"{cred.host} -> {host} {'验证成功' if ok else '验证失败'}")

    # 贴近日常使用的复核：系统 ssh 使用默认密钥集合，不带 -i / IdentitiesOnly。
    default_ok, default_detail, ssh_available = _default_ssh_check(
        cred.host, cred.user, port=cred.port)
    if not ssh_available:
        run_log.log("INFO",
                   f"{local_ip} -> {cred.host} 默认 ssh 复核跳过（{default_detail}）")
        default_ok = True
    elif default_ok:
        run_log.detail(f"{local_ip} -> {cred.host} 默认 ssh 验证成功")
    else:
        run_log.log("FAIL",
                   f"{local_ip} -> {cred.host} 默认 ssh 验证失败 [{default_detail}]；"
                   f"请检查本机 ~/.ssh/id_rsa.pub 是否与私钥一致")
    return VerifyResult(True, reverse_ok, mutual_pass, len(peers), default_ok)


def cluster_nopass(args: Any) -> int:
    """配置集群免密。返回 0=全部通过，1=配置或验证失败，2=参数/环境准备失败。"""
    run_log = RunLog(args, "cluster_nopass")

    run_log.info("=" * 50)
    run_log.info("集群SSH免密配置开始")
    run_log.info("=" * 50)

    if not _check_paramiko_installed(run_log):
        return 2

    node_text = str(getattr(args, "node", "") or "").strip()

    try:
        nodes = _resolve_targets(args)
    except ValueError as e:
        run_log.fail(f"参数解析错误: {e}")
        return 2

    all_p2p = bool(getattr(args, "all_p2p", False))
    scope = "双向：当前机器 ↔ 目标节点"
    if all_p2p:
        scope += "；目标节点两两互配"
    run_log.info(f"解析到 {len(nodes)} 个目标节点（{scope}）")

    fix_pub = bool(getattr(args, "fix_pub", False))
    try:
        local_public_key = _prepare_local_key(Path.home() / ".ssh", run_log, fix_pub)
    except Exception as exc:
        run_log.fail(f"SSH密钥准备失败: {exc}")
        return 2

    if not _fill_passwords(nodes, run_log):
        return 2

    total_nodes = len(nodes)
    max_workers = max(1, min(getattr(args, "parallel", 8) or 8, total_nodes))

    node_results = _run_parallel(
        nodes,
        lambda _idx, node: _process_ip(node, local_public_key, node_text, run_log),
        max_workers)
    remote_keys = [result.remote_key for result in node_results]
    skip_count = sum(1 for r in node_results if r.forward_ok and not r.processed)
    success_count = sum(1 for r in node_results if r.forward_ok and r.processed)
    fail_count = total_nodes - skip_count - success_count
    reverse_fail_count = sum(1 for r in node_results if r.forward_ok and not r.reverse_ok)

    mutual_fail_count = 0
    if all_p2p and total_nodes > 1:
        run_log.info("")
        if not any(remote_keys):
            run_log.info("目标节点两两互配免密：跳过（未获取到任何节点公钥）")
        else:
            run_log.info("目标节点两两互配免密")

            def peer_keys_for(idx: int) -> list[tuple[str, str]]:
                return [(remote_keys[j - 1], nodes[j - 1].host)
                        for j in range(1, total_nodes + 1)
                        if j != idx and remote_keys[j - 1]]

            mutual_results = _run_parallel(
                nodes,
                lambda idx, node: _install_peer_keys(node, peer_keys_for(idx), run_log),
                max_workers)
            mutual_fail_count = sum(1 for ok in mutual_results if not ok)

    run_log.info("")
    run_log.info("验证阶段：真实登录验证配置结果")

    def verify_peers_for(idx: int) -> list[tuple[str, str, int, int]]:
        if not all_p2p:
            return []
        return [(peer.user, peer.host, peer.port, j)
                for j, peer in enumerate(nodes, 1) if j != idx]

    verify_results = _run_parallel(
        nodes,
        lambda idx, node: _verify_node(node, verify_peers_for(idx), run_log),
        max_workers)
    verify_fail_count = sum(1 for r in verify_results if not r.ok)
    default_ssh_fail_count = sum(
        1 for r in verify_results if r.forward_ok and not r.default_ssh_ok)

    run_log.info("")
    mutual_summary = f"  互配失败 {mutual_fail_count}" if all_p2p else ""
    run_log.info(f"配置汇总: 节点总数 {len(nodes)}  新增配置 {success_count}  "
                 f"已配置 {skip_count}  配置失败 {fail_count}  "
                 f"反向失败 {reverse_fail_count}{mutual_summary}")
    run_log.info(f"验证汇总: 节点总数 {total_nodes}  通过 {total_nodes - verify_fail_count}  "
                 f"验证失败 {verify_fail_count}  默认ssh复核失败 {default_ssh_fail_count}")
    if fail_count or reverse_fail_count or mutual_fail_count or verify_fail_count:
        mutual_fail = f"  互配失败 {mutual_fail_count}" if all_p2p else ""
        run_log.fail(
            f"[FAIL] 批量SSH免密配置与验证未全部通过: "
            f"配置失败 {fail_count}  反向失败 {reverse_fail_count}"
            f"{mutual_fail}  验证失败 {verify_fail_count}"
        )
        return 1
    run_log.ok("[DONE] 批量SSH免密配置与验证完成")
    return 0


CLUSTER_NOPASS_OPTIONS = ("all_p2p", "fix_pub", "node")


def _request_from_args(args):
    return request_from_args(args, "cluster_nopass", options={
        name: getattr(args, name) for name in CLUSTER_NOPASS_OPTIONS
        if hasattr(args, name)
    })


def _args_from_request(request):
    from sprinkler.arguments import get_args_parser

    args = get_args_parser().parse_args([])
    for name in CLUSTER_NOPASS_OPTIONS:
        if name in request.options:
            setattr(args, name, request.options[name])
    args.parallel = request.parallel
    args._request_nodes = [
        NodeCred(host=str(target.host).strip(), user=target.user or "root",
                 password=target.password or "", port=target.port)
        for target in request.targets
    ]
    args.ip = ",".join(
        f"{target.host}:{target.port}" if target.port != 22 else target.host
        for target in request.targets)
    args.user = ",".join(target.user or "root" for target in request.targets)
    args.pwd = ",".join(target.password or "" for target in request.targets)
    return args


@register_feature(
    "cluster_nopass", target_type="cpu_os", supports_local=False,
    option_names=CLUSTER_NOPASS_OPTIONS, connection_type="ssh_os")
def _cluster_nopass_request(request, run_log=None):
    try:
        rc = cluster_nopass(_args_from_request(request))
    except Exception as exc:
        return RunResult(feature=request.feature, ok=False, errors=[str(exc)])
    return RunResult(
        feature=request.feature, ok=rc == 0, data={"rc": rc},
        errors=[] if rc == 0 else [f"cluster_nopass exited with {rc}"],
    )


def cluster_nopass_request_execute(args):
    try:
        request = _request_from_args(args)
    except Exception as exc:
        run_log = RunLog(args, "cluster_nopass")
        run_log.fail(f"error: {exc}")
        return 2
    result = run_feature(request)
    return int(result.data.get("rc", 0 if result.ok else 1))
