"""共享 SSH 免密探测工具。

只做「能否仅密钥登录」的探测，不执行实际业务命令。``@no_pass``、PRBS、
``-execute-npu`` 等需要判断免密是否可用的地方统一复用这里，避免各写一套
ssh 参数与超时逻辑。
"""

from __future__ import annotations

import subprocess
from concurrent.futures import ThreadPoolExecutor
from typing import Iterable, List, Tuple

DEFAULT_PROBE_TIMEOUT = 5
DEFAULT_PROBE_WORKERS = 8

# 仅密钥认证：BatchMode 禁止任何交互式提问，避免卡在密码输入。
SSH_PROBE_OPTIONS = (
    "-o", "BatchMode=yes",
    "-o", "PasswordAuthentication=no",
    "-o", "StrictHostKeyChecking=no",
    "-o", "UserKnownHostsFile=/dev/null",
    "-o", "LogLevel=ERROR",
)


def last_line(text: str) -> str:
    """取输出最后一条非空行，用于展示失败原因。"""
    lines = [line.strip() for line in str(text or "").splitlines() if line.strip()]
    return lines[-1] if lines else ""


def probe_ssh(host_alias: str, timeout: int = DEFAULT_PROBE_TIMEOUT) -> Tuple[bool, str]:
    """探测 ``ssh <host_alias> true``，返回 (是否成功, 失败原因)。"""
    cmd = ["ssh", *SSH_PROBE_OPTIONS, "-o", f"ConnectTimeout={timeout}",
           host_alias, "true"]
    try:
        done = subprocess.run(
            cmd,
            stdin=subprocess.DEVNULL, capture_output=True, text=True,
            encoding="utf-8", errors="replace", timeout=timeout + 2,
        )
    except FileNotFoundError:
        return False, "未找到 ssh 可执行文件"
    except PermissionError:
        return False, "执行 ssh 权限不足"
    except subprocess.TimeoutExpired:
        return False, f"SSH 探测超时（{timeout + 2}s）"
    except OSError as exc:
        return False, f"执行 ssh 失败: {exc}"

    if done.returncode == 0:
        return True, ""
    return False, last_line(done.stderr) or last_line(done.stdout) or f"rc={done.returncode}"


def probe_many(aliases: Iterable[str], timeout: int = DEFAULT_PROBE_TIMEOUT,
               workers: int = DEFAULT_PROBE_WORKERS) -> List[Tuple[str, bool, str]]:
    """并行探测多个别名，按输入顺序返回 [(alias, ok, reason)]。"""
    aliases = list(aliases)
    if not aliases:
        return []
    results = {}
    with ThreadPoolExecutor(max_workers=max(1, min(workers, len(aliases)))) as pool:
        futures = {pool.submit(probe_ssh, alias, timeout): alias for alias in aliases}
        for future, alias in futures.items():
            try:
                results[alias] = future.result()
            except Exception as exc:  # 防御：单卡异常不应中断整轮探测
                results[alias] = (False, f"{type(exc).__name__}: {exc}")
    return [(alias, *results[alias]) for alias in aliases]
