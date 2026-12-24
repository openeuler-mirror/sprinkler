"""交互式密码输入：用户未提供密码时提示输入。

同一类别（bmc/1213/huawei/sfu_com 等）在一个进程内只提示一次，
避免批量连接时对每台设备重复询问。非交互终端下返回空串。
"""
import contextvars
import getpass
import sys
import threading
from contextlib import contextmanager

_prompted = {}
_lock = threading.Lock()
_noninteractive = contextvars.ContextVar("sprinkler_noninteractive", default=False)


@contextmanager
def noninteractive():
    """Disable password prompts for the current execution context."""
    token = _noninteractive.set(True)
    try:
        yield
    finally:
        _noninteractive.reset(token)


def is_noninteractive() -> bool:
    """True inside a noninteractive() scope."""
    return _noninteractive.get()


def prompt_password(category: str, label: str = "") -> str:
    """提示用户输入密码并缓存该类别；非交互终端返回空串。"""
    category = str(category or "default")
    if _noninteractive.get():
        return ""
    with _lock:
        if category in _prompted:
            return _prompted[category]
        if not sys.stdin.isatty():
            _prompted[category] = ""
            return ""
        prompt = f"请输入{label or category}密码: "
        _prompted[category] = getpass.getpass(prompt)
        return _prompted[category]
