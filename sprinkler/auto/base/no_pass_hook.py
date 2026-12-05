"""``@no_pass`` 装饰器：依赖 SSH 免密的函数执行前自动检测并配置免密。

用法::

    from sprinkler.auto.base.no_pass_hook import no_pass

    @no_pass
    def collect_logs(args):
        ...

首次调用时检测 ``~/.sprinkler/config.conf`` 是否存在、``ssh root@npu<N>``
是否可免密登录；任一不满足则自动执行一次 ``no_pass_check``（等价于
``sprinkler -no-pass``）。同一进程内配置成功后不再重复执行。

检测/探测/配置逻辑全部复用 ``no_pass`` 模块，本文件只负责装饰器调度。
被装饰函数带 ``args`` 参数时直接复用；否则回退到 ``sprinkler.arguments.get_args()``，
以便继承 ``-hwpw``/``-rtpw``/``-jobs``/``-log-root``。
"""

from __future__ import annotations

import datetime
import functools
import inspect
import threading

from sprinkler.logging import Colors

_lock = threading.Lock()
_ready = False
_applied = None


def _report(message: str, color: str = ""):
    line = f"{datetime.datetime.now():%Y-%m-%d %H:%M:%S} - {message}"
    print(f"{color}{line}{Colors.RESET}" if color else line)


def _extract_args(func, call_args, call_kwargs):
    if call_kwargs.get("args") is not None:
        return call_kwargs["args"]
    try:
        params = list(inspect.signature(func).parameters)
    except (TypeError, ValueError):
        params = []
    if "args" in params and params.index("args") < len(call_args):
        return call_args[params.index("args")]
    try:
        from sprinkler.arguments import get_args
        return get_args()
    except Exception:
        return None


def _show_probe_result(results):
    """打印免密探测结果：失败 NPU 及原因。"""
    failed = [item for item in results if not item[1]]
    _report(f"免密检查失败: {len(failed)}/{len(results)} 张卡不可用", Colors.RED)
    for alias, _, reason in failed:
        _report(f"  {alias}: {reason}", Colors.RED)
    _report("提示: 请先执行 sprinkler -no-pass 修复；若只需使用部分已就绪的 NPU，"
            "可加 -force 重试", Colors.YELLOW)


def _ensure(args) -> bool:
    global _ready, _applied
    from sprinkler.auto.base.no_pass import (
        config_file_path, no_pass_check, probe_npu_aliases,
    )

    with _lock:
        # 显式传密码时强制重新配置一次，避免沿用旧 config
        forced_key = ((getattr(args, "hwpw", "") or ""),
                      (getattr(args, "rtpw", "") or ""))
        forced = bool(forced_key[0] or forced_key[1])
        if _ready and (not forced or forced_key == _applied):
            return True
        if not forced and config_file_path().exists():
            results = probe_npu_aliases()
            if all(ok for _, ok, _ in results):
                _ready = True
                return True

        _report("检测到免密未配置或不可用，自动执行免密配置...", Colors.YELLOW)
        no_pass_check(args)
        results = probe_npu_aliases()
        ready_count = sum(1 for _, ok, _ in results if ok)
        if ready_count == len(results):
            _ready = True
            _applied = forced_key
            return True

        _show_probe_result(results)
        if getattr(args, "force", False) and ready_count:
            _report(f"已指定 -force，使用 {ready_count}/{len(results)} 张已就绪的 "
                    f"NPU 继续执行", Colors.YELLOW)
            _ready = True
            _applied = forced_key
            return True
        return False


def no_pass(func=None, *, strict: bool = True):
    """在函数执行前确保 SSH 免密可用。

    :param strict: 配置失败时抛 ``RuntimeError``；``False`` 仅告警后继续。
    """
    def decorate(fn):
        @functools.wraps(fn)
        def wrapper(*call_args, **call_kwargs):
            args = _extract_args(fn, call_args, call_kwargs)
            if not _ensure(args):
                message = ("SSH 免密未全部就绪，已中止。可先执行 sprinkler -no-pass 修复；"
                           "若只需使用部分已就绪的 NPU，请加 -force 重试")
                if strict:
                    raise RuntimeError(message)
                _report(message, Colors.RED)
            return fn(*call_args, **call_kwargs)
        return wrapper

    return decorate(func) if func is not None else decorate
