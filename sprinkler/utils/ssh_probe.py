"""共享 SSH 免密探测与前置检查工具。"""

from __future__ import annotations

import functools
import inspect
import subprocess
import threading
from concurrent.futures import ThreadPoolExecutor
from typing import Callable, Iterable, List, Optional, Sequence, Tuple

DEFAULT_PROBE_TIMEOUT = 5
DEFAULT_PROBE_WORKERS = 8

# 仅密钥认证，禁止交互。
SSH_PROBE_OPTIONS = (
    "-o", "BatchMode=yes",
    "-o", "PasswordAuthentication=no",
    "-o", "StrictHostKeyChecking=no",
    "-o", "UserKnownHostsFile=/dev/null",
    "-o", "LogLevel=ERROR",
)

# probe_ssh_detailed 的错误分类
ERR_NONE = ""
ERR_AUTH = "auth"
ERR_CONFIG = "config"
ERR_TIMEOUT = "timeout"
ERR_DEPENDENCY = "dependency"
ERR_OTHER = "other"

DEFAULT_HINT = "请先执行 sprinkler -no-pass 配置免密；若只需使用部分已就绪的 NPU，可加 -force 重试"

ProbeResult = Tuple[str, bool, str]  # (alias, ok, reason)


def last_line(text: str) -> str:
    """取输出最后一条非空行，用于展示失败原因。"""
    lines = [line.strip() for line in str(text or "").splitlines() if line.strip()]
    return lines[-1] if lines else ""


def classify_ssh_error(detail: str, returncode: int = -1) -> str:
    """将 ssh 失败输出归类为 ERR_*。"""
    if returncode == 0:
        return ERR_NONE
    low = str(detail or "").lower()
    if "could not resolve hostname" in low or "bad configuration" in low \
            or "no such identity" in low:
        return ERR_CONFIG
    if "permission denied" in low or "publickey" in low or "host key verification" in low:
        return ERR_AUTH
    return ERR_OTHER


def probe_ssh_detailed(host_alias: str, timeout: int = DEFAULT_PROBE_TIMEOUT) -> Tuple[bool, str, str]:
    """探测 ``ssh <host_alias> true``，返回 ``(是否成功, 失败原因, 错误分类)``。"""
    cmd = ["ssh", *SSH_PROBE_OPTIONS, "-o", f"ConnectTimeout={timeout}",
           host_alias, "true"]
    try:
        done = subprocess.run(
            cmd,
            stdin=subprocess.DEVNULL, capture_output=True, text=True,
            encoding="utf-8", errors="replace", timeout=timeout + 2,
        )
    except FileNotFoundError:
        return False, "未找到 ssh 可执行文件", ERR_DEPENDENCY
    except PermissionError:
        return False, "执行 ssh 权限不足", ERR_DEPENDENCY
    except subprocess.TimeoutExpired:
        return False, f"SSH 探测超时（{timeout + 2}s）", ERR_TIMEOUT
    except OSError as exc:
        return False, f"执行 ssh 失败: {exc}", ERR_DEPENDENCY

    if done.returncode == 0:
        return True, "", ERR_NONE
    detail = last_line(done.stderr) or last_line(done.stdout) or f"rc={done.returncode}"
    return False, detail, classify_ssh_error(detail, done.returncode)


def probe_ssh(host_alias: str, timeout: int = DEFAULT_PROBE_TIMEOUT) -> Tuple[bool, str]:
    """旧接口：仅返回 (ok, reason)。"""
    ok, reason, _ = probe_ssh_detailed(host_alias, timeout)
    return ok, reason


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
            except Exception as exc:  # 单卡异常不影响整轮
                results[alias] = (False, f"{type(exc).__name__}: {exc}")
    return [(alias, *results[alias]) for alias in aliases]


def _c(text: str, color: str) -> str:
    """惰性着色，取不到 Colors 时退化为纯文本。"""
    try:
        from sprinkler.logging import Colors
        code = getattr(Colors, color, "") or ""
        reset = getattr(Colors, "RESET", "") or ""
        return f"{code}{text}{reset}" if code else text
    except Exception:
        return text


def _emit(text: str, color: str = "", out: Callable[[str], None] = print) -> None:
    try:
        out(_c(text, color) if color else text)
    except Exception:
        print(text)


def report_probe_results(results: Sequence[ProbeResult], *, subject: str = "NPU",
                         hint: str = "", out: Callable[[str], None] = print) -> List[ProbeResult]:
    """打印探测结果（成功/失败明细 + 修复提示），返回失败列表。"""
    results = list(results)
    failed = [item for item in results if not item[1]]
    if not failed:
        _emit(f"{subject} 免密检查通过: {len(results)} 项均可 ssh 登录", "GREEN", out)
        return []
    _emit(f"{subject} 免密检查失败: {len(failed)}/{len(results)} 项不可免密登录", "RED", out)
    for alias, _ok, reason in failed:
        _emit(f"  {alias}: {reason}", "RED", out)
    if hint:
        _emit(f"提示: {hint}", "YELLOW", out)
    return failed


def default_npu_aliases() -> List[str]:
    """默认探测目标：``npu<rank>``，rank 取自 host/device pair，缺失时按 8 卡兜底。"""
    try:
        from sprinkler.config.host_device_pairs import get_host_and_device_pairs
        ranks = sorted(get_host_and_device_pairs().keys())
    except Exception:
        ranks = []
    ranks = ranks or list(range(8))
    return [f"npu{rank}" for rank in ranks]


def _resolve_aliases(aliases) -> List[str]:
    """解析别名来源：None（默认 NPU）、callable 或 iterable。"""
    if aliases is None:
        return default_npu_aliases()
    if callable(aliases):
        aliases = aliases()
    return list(aliases or [])


def ensure_ssh(aliases=None, *, timeout: int = DEFAULT_PROBE_TIMEOUT,
               workers: int = DEFAULT_PROBE_WORKERS,
               reconfigure: Optional[Callable[[object], Optional[bool]]] = None,
               args: object = None, subject: str = "NPU", hint: str = DEFAULT_HINT,
               report: bool = True, out: Callable[[str], None] = print
               ) -> Tuple[bool, List[ProbeResult]]:
    """探测别名是否可免密登录；失败时可执行一次 reconfigure 再复探测。"""
    targets = _resolve_aliases(aliases)
    if not targets:
        return True, []

    results = probe_many(targets, timeout, workers)
    failed = report_probe_results(results, subject=subject, hint=hint, out=out) if report \
        else [item for item in results if not item[1]]
    if not failed:
        return True, results

    if reconfigure is not None:
        try:
            decision = reconfigure(args)
        except Exception as exc:
            _emit(f"免密配置执行失败: {type(exc).__name__}: {exc}", "RED", out)
            decision = False
        if decision is not False:
            results = probe_many(targets, timeout, workers)
            failed = report_probe_results(results, subject=subject, hint=hint, out=out) if report \
                else [item for item in results if not item[1]]
            if not failed:
                return True, results

    return False, results


def _extract_args(func, call_args, call_kwargs):
    """从被装饰函数的实参里取出 ``args``（用于读 ``-force`` 等开关）。"""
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


def _accepts_kwarg(func, name: str) -> bool:
    try:
        return name in inspect.signature(func).parameters
    except (TypeError, ValueError):
        return False


def _failure_message(results: Sequence[ProbeResult], hint: str) -> str:
    failed = [item for item in results if not item[1]]
    names = ", ".join(item[0] for item in failed[:6])
    if len(failed) > 6:
        names += f" 等 {len(failed)} 项"
    return f"SSH 免密未就绪（{names}）。{hint}"


def ssh_probe(aliases=None, *, timeout: int = DEFAULT_PROBE_TIMEOUT,
              workers: int = DEFAULT_PROBE_WORKERS, policy: str = "raise",
              reconfigure: Optional[Callable[[object], Optional[bool]]] = None,
              force_reconfigure: Optional[Callable[[object], bool]] = None,
              allow_partial: bool = False, force_flag: str = "force",
              pass_results: bool = False, results_kwarg: str = "probe_results",
              subject: str = "NPU", hint: str = DEFAULT_HINT,
              report: bool = True, default=None, once: bool = False,
              out: Callable[[str], None] = print):
    """装饰器：函数执行前确保 SSH 免密可用。"""
    if policy not in ("raise", "warn", "skip"):
        raise ValueError(f"policy 只能是 raise/warn/skip，收到: {policy}")

    def decorate(fn):
        ready = threading.Event()
        lock = threading.Lock()
        cached_results: List[ProbeResult] = []

        def _probe(args, pre_reconfigure):
            active_reconfigure = reconfigure
            if pre_reconfigure:
                try:
                    reconfigure(args)
                except Exception as exc:
                    _emit(f"免密配置执行失败: {type(exc).__name__}: {exc}", "RED", out)
                active_reconfigure = None
            return ensure_ssh(
                aliases, timeout=timeout, workers=workers,
                reconfigure=active_reconfigure, args=args,
                subject=subject, hint=hint, report=report, out=out,
            )

        def _forced(args) -> bool:
            forced = bool(allow_partial)
            if args is not None:
                forced = forced or bool(getattr(args, force_flag, False))
            return forced

        def _apply_policy(args, ok, results):
            """返回 ``(是否直接返回, 返回值)``；``False`` 表示继续执行函数体。"""
            if ok:
                return False, None
            ready_count = sum(1 for item in results if item[1])
            if _forced(args) and ready_count:
                _emit(f"已指定 -force，使用 {ready_count}/{len(results)} 项已就绪的目标继续执行",
                      "YELLOW", out)
                return False, None
            message = _failure_message(results, hint)
            if policy == "raise":
                raise RuntimeError(message)
            _emit(message, "RED", out)
            return policy == "skip", default

        @functools.wraps(fn)
        def wrapper(*call_args, **call_kwargs):
            nonlocal cached_results
            args = _extract_args(fn, call_args, call_kwargs)
            results: List[ProbeResult] = []

            # 强制重配优先于缓存
            pre_reconfigure = False
            if force_reconfigure is not None and reconfigure is not None:
                try:
                    pre_reconfigure = bool(force_reconfigure(args))
                except Exception:
                    pre_reconfigure = False

            if once:
                with lock:
                    if ready.is_set() and not pre_reconfigure:
                        results = cached_results
                    else:
                        ok, results = _probe(args, pre_reconfigure)
                        forced_partial = (not ok) and _forced(args)                             and any(item[1] for item in results)
                        if ok or forced_partial:
                            cached_results = results
                            ready.set()
                        should_return, value = _apply_policy(args, ok, results)
                        if should_return:
                            return value
            else:
                ok, results = _probe(args, pre_reconfigure)
                should_return, value = _apply_policy(args, ok, results)
                if should_return:
                    return value

            if pass_results and _accepts_kwarg(fn, results_kwarg):
                call_kwargs[results_kwarg] = results
            return fn(*call_args, **call_kwargs)

        return wrapper

    return decorate
