"""
配置CPU大页内存功能
功能: 开启CPU大页内存(HugePages), 不配置寄存器
"""

from concurrent.futures import ThreadPoolExecutor
import os
import shlex
from dataclasses import replace
from pathlib import Path

from sprinkler.base.log import RunLog
from sprinkler.cli_adapter import request_from_args
from sprinkler.connect.targets import local_target
from sprinkler.execution import (
    RunRequest,
    RunResult,
    execute_commands,
    register_feature,
    run_feature,
)

DEFAULT_HUGEPAGES_COUNT = 8192
DEFAULT_NR_HUGEPAGES_PATH = "/proc/sys/vm/nr_hugepages"
DEFAULT_MEMINFO_PATH = "/proc/meminfo"


def read_hugepages_count(path: str = DEFAULT_NR_HUGEPAGES_PATH):
    """读取大页数量，读取失败时返回 None"""
    try:
        return int(Path(path).read_text().strip())
    except (OSError, PermissionError, ValueError):
        return None


def hugepages_target(count=None) -> int:
    """目标页数，未指定时读取 HUGEPAGES_COUNT，默认 8192"""
    return int(count) if count is not None else int(os.getenv("HUGEPAGES_COUNT", "8192"))


def _node_label(target):
    return str(getattr(target, "name", "") or getattr(target, "host", "") or "target")


def _parse_count(text):
    try:
        return int(str(text or "").strip())
    except (TypeError, ValueError):
        return None


def _meminfo_lines(text):
    return [
        line.strip() for line in str(text or "").splitlines()
        if "Huge" in line or "MemTotal" in line or "MemFree" in line
    ]


def _write_hugepages_command(count, nr_path):
    quoted = shlex.quote(nr_path)
    inner = f"printf %s {int(count)} > {quoted}"
    return (
        f"printf %s {int(count)} > {quoted} 2>/dev/null || "
        f"sudo -n bash -c {shlex.quote(inner)}"
    )


def _request_from_args(args):
    return request_from_args(args, "config_hugepage", options={
        "hugepages_count": hugepages_target(),
        "nr_hugepages_path": DEFAULT_NR_HUGEPAGES_PATH,
        "meminfo_path": DEFAULT_MEMINFO_PATH,
    })


@register_feature(
    "config_hugepage", target_type="cpu_os",
    option_names=("hugepages_count", "nr_hugepages_path", "meminfo_path"))
def _run_request(request, run_log=None):
    options = request.options
    try:
        count_raw = options.get("hugepages_count")
        count = int(count_raw) if count_raw not in (None, "") else hugepages_target()
    except (TypeError, ValueError) as exc:
        return RunResult(feature=request.feature, ok=False,
                         errors=[f"hugepages_count 无效: {options.get('hugepages_count')!r}"])
    nr_path = str(options.get("nr_hugepages_path") or DEFAULT_NR_HUGEPAGES_PATH)
    meminfo_path = str(options.get("meminfo_path") or DEFAULT_MEMINFO_PATH)
    read_nr_command = f"cat {shlex.quote(nr_path)}"
    read_mem_command = f"cat {shlex.quote(meminfo_path)}"

    try:
        initial = execute_commands(request, [read_nr_command], run_log=run_log) or []
    except Exception as exc:
        return RunResult(feature=request.feature, ok=False, errors=[str(exc)])
    if len(initial) != len(request.targets):
        return RunResult(
            feature=request.feature, ok=False,
            errors=[f"执行结果数量异常: 期望 {len(request.targets)}，实际 {len(initial)}"])

    current_counts = [_parse_count(result.get("stdout")) for result in initial]
    pending = [index for index, current in enumerate(current_counts)
               if current is None or current < count]
    write_command = _write_hugepages_command(count, nr_path)
    write_commands = [read_mem_command, write_command, read_nr_command, read_mem_command]
    write_results = {}
    if pending:
        def write_one(index):
            sub_request = replace(request, targets=(request.targets[index],), parallel=1)
            try:
                return index, execute_commands(
                    sub_request, write_commands, run_log=run_log) or [], None
            except Exception as exc:
                return index, [], exc

        with ThreadPoolExecutor(
                max_workers=min(request.parallel, len(pending))) as pool:
            for index, sub_results, error in pool.map(write_one, pending):
                write_results[index] = (sub_results, error)

    rows = []
    all_results = list(initial)
    all_ok = True
    for index, target in enumerate(request.targets):
        node = _node_label(target)
        current = current_counts[index]
        messages = []
        if current is not None and current >= count:
            messages.append({
                "level": "OK",
                "text": f"大页内存已配置: nr_hugepages = {current} (>= {count})，跳过配置",
            })
            messages.append({"level": "INFO", "text": "=" * 40})
            rows.append({
                "node": node, "ok": True, "hugepages_count": count,
                "before": current, "after": current, "skipped": True,
                "meminfo_before_lines": [], "meminfo_after_lines": [],
                "messages": messages,
            })
            continue

        sub_results, error = write_results[index]
        if error is not None:
            rows.append({
                "node": node, "ok": False, "hugepages_count": count,
                "before": current, "after": None, "skipped": False,
                "meminfo_before_lines": [], "meminfo_after_lines": [],
                "messages": [{"level": "FAIL", "text": str(error)}],
            })
            all_ok = False
            continue
        all_results.extend(sub_results)
        if len(sub_results) < len(write_commands):
            messages = [{"level": "FAIL", "text": "配置命令执行结果不完整"}]
            rows.append({
                "node": node, "ok": False, "hugepages_count": count,
                "before": current, "after": None, "skipped": False,
                "meminfo_before_lines": [], "meminfo_after_lines": [],
                "messages": messages,
            })
            all_ok = False
            continue

        before_lines = _meminfo_lines(sub_results[0].get("stdout"))
        write_result = sub_results[1]
        write_ok = bool(write_result.get("ok"))
        after = _parse_count(sub_results[2].get("stdout"))
        after_lines = _meminfo_lines(sub_results[3].get("stdout"))
        write_detail = str(write_result.get("stderr") or write_result.get("stdout") or
                           write_result.get("error_type") or "").strip()

        messages.append({"level": "INFO", "text": "配置前内存信息:"})
        messages.extend({"level": "INFO", "text": f"  {line}"} for line in before_lines)
        messages.append({"level": "INFO", "text": f"设置大页数量: {count}"})
        if write_ok:
            messages.append({"level": "OK", "text": f"大页内存配置成功: {count} 页"})
            messages.append({"level": "INFO", "text": "配置后内存信息:"})
            messages.extend({"level": "INFO", "text": f"  {line}"} for line in after_lines)
            if after == count:
                messages.append({"level": "OK",
                                 "text": f"验证通过: nr_hugepages = {after}"})
            else:
                messages.append({
                    "level": "FAIL",
                    "text": f"验证失败: 期望 {count}, 实际 {after if after is not None else '读取失败'}",
                })
        else:
            detail = f": {write_detail}" if write_detail else ""
            messages.append({"level": "FAIL", "text": f"大页内存配置失败{detail}"})
        messages.append({"level": "INFO", "text": "=" * 40})

        row_ok = write_ok and after == count
        if row_ok:
            messages.append({"level": "OK", "text": "CPU大页内存配置完成"})
        else:
            messages.append({"level": "FAIL", "text": "CPU大页内存配置失败"})
        all_ok = all_ok and row_ok
        rows.append({
            "node": node, "ok": row_ok, "hugepages_count": count,
            "before": current, "after": after, "skipped": False,
            "meminfo_before_lines": before_lines,
            "meminfo_after_lines": after_lines,
            "messages": messages,
        })

    errors = [
        f"[{row['node']}] {message['text']}"
        for row in rows for message in row["messages"]
        if message["level"] == "FAIL"
    ]
    return RunResult(
        feature=request.feature, ok=bool(rows) and all_ok,
        data={"rows": rows}, targets=list(all_results), errors=errors,
    )


def _emit_messages(log, rows):
    for row in rows:
        for message in row.get("messages") or []:
            if message["level"] == "OK":
                log.ok(message["text"])
            elif message["level"] == "FAIL":
                log.fail(message["text"])
            else:
                log.info(message["text"])


def hugepages_configured(count=None) -> bool:
    """当前大页数量是否已达到目标值"""
    current = read_hugepages_count()
    return current is not None and current >= hugepages_target(count)


def ensure_hugepages(log, count=None) -> bool:
    """确保本机大页数量达到目标值，已配置则跳过。"""
    request = RunRequest(
        feature="config_hugepage", targets=(local_target("cpu_os"),),
        options={"hugepages_count": hugepages_target(count)},
    )
    result = run_feature(request, run_log=log)
    _emit_messages(log, (result.data or {}).get("rows") or [])
    return result.ok


def config_hugepage_check(args) -> int:
    log = RunLog(args, "config_hugepage")
    print(f"日志目录: {log.path}")
    try:
        request = _request_from_args(args)
    except Exception as exc:
        log.fail(str(exc))
        log.finish_log_dir()
        return 1

    result = run_feature(request, run_log=log)
    rows = (result.data or {}).get("rows") or []
    if not rows:
        log.fail("; ".join(result.errors) or "执行失败")
        log.finish_log_dir()
        return 1
    _emit_messages(log, rows)
    log.finish_log_dir()
    return 0 if result.ok else 1
