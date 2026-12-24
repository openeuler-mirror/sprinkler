"""Query CPU frequency configuration locally or on remote CPU OS nodes."""

import re
import unicodedata
from collections import Counter

from sprinkler.base.log import RunLog
from sprinkler.cli_adapter import request_from_args
from sprinkler.execution import (
    RunResult,
    execute_commands,
    register_feature,
    run_feature,
)


LSHW_CMD = "lshw -c cpu"
FREQ_CMD = "cpupower frequency-info"
GOVERNOR_CMD = (
    'found=0; for p in /sys/devices/system/cpu/cpu[0-9]*; do '
    '[ -d "$p" ] || continue; '
    'if [ -f "$p/online" ]; then online=$(cat "$p/online" 2>/dev/null) || exit 1; '
    '[ "$online" = 0 ] && continue; [ "$online" = 1 ] || exit 1; fi; '
    'found=1; printf "%s=" "${p##*/}"; '
    'cat "$p/cpufreq/scaling_governor" 2>/dev/null || printf "unavailable\\n"; '
    'done; [ "$found" -eq 1 ] || exit 1'
)
COMMANDS = (LSHW_CMD, FREQ_CMD, GOVERNOR_CMD)


def _error(result):
    lines = (result.get("stderr") or "").strip().splitlines()
    return lines[-1] if lines else "命令执行失败"


def _mhz(value):
    match = re.fullmatch(r"\s*([\d.]+)\s*([kmg])hz\s*", value or "", re.I)
    if not match:
        return None
    return float(match.group(1)) * {"k": .001, "m": 1, "g": 1000}[match.group(2).lower()]


def _frequency_comparison(cpu):
    size, capacity = _mhz(cpu.get("size")), _mhz(cpu.get("capacity"))
    if size is None or capacity is None:
        return "频率格式无法比较"
    delta = size - capacity
    if abs(delta) < 1e-9:
        return "与标称频率相同"
    return f"{'高于' if delta > 0 else '低于'}标称频率 {abs(delta):g} MHz"


def _parse(node, results):
    lshw, frequency, governors = results
    errors = []
    hardware_errors, policy_errors, governor_errors = [], [], []
    cpus = []
    if lshw.get("rc") != 0:
        hardware_errors.append(f"lshw: {_error(lshw)}")
    else:
        blocks = re.split(r"(?m)^\s*\*-cpu(?::\d+)?\s*$", lshw.get("stdout", ""))[1:]
        for block in blocks:
            fields = dict(re.findall(r"(?m)^\s*(version|slot|size|capacity):\s*(.*?)\s*$", block))
            cpus.append(fields)
        if not cpus or any(not cpu.get("version") or not cpu.get("size") or not cpu.get("capacity") for cpu in cpus):
            hardware_errors.append("lshw 未完整读取 CPU 型号、当前频率或标称频率")

    freq_text = frequency.get("stdout", "")
    policy = re.search(r'current policy:.*?The governor\s+["\']([^"\']+)["\']', freq_text, re.I | re.S)
    current = re.search(r"current CPU frequency:\s*([\d.]+\s*[kmg]hz[^\n]*)", freq_text, re.I)
    limits = re.search(r"hardware limits:\s*([^\n]+)", freq_text, re.I)
    if frequency.get("rc") != 0:
        policy = current = limits = None
        policy_errors.append(f"cpupower: {_error(frequency)}")
    elif not policy:
        policy_errors.append("cpupower 未读取当前策略")

    governor_values = {}
    if governors.get("rc") != 0:
        governor_errors.append(f"scaling_governor: {_error(governors)}")
    else:
        malformed = False
        for line in governors.get("stdout", "").splitlines():
            match = re.fullmatch(r"(cpu\d+)=(\S+)", line.strip())
            if match and match.group(1) not in governor_values:
                governor_values[match.group(1)] = match.group(2).lower()
            else:
                malformed = True
        if malformed or not governor_values or "unavailable" in governor_values.values():
            governor_errors.append("未完整读取在线 CPU 的 scaling_governor")

    errors = hardware_errors + policy_errors + governor_errors

    non_performance = [cpu for cpu, value in governor_values.items()
                       if value not in {"performance", "unavailable"}]
    current_policy = policy.group(1).lower() if policy else "未知"
    if non_performance or (policy and current_policy != "performance"):
        status = "未开启"
    elif policy_errors or governor_errors:
        status = "无法判断"
    else:
        status = "已开启"
    cpu_text = "; ".join(
        f"{cpu.get('slot', f'CPU{index}')} {cpu.get('version', '未知')} "
        f"{cpu.get('size', '?')}/{cpu.get('capacity', '?')}"
        for index, cpu in enumerate(cpus)) or "不可用"
    counts = {}
    for value in governor_values.values():
        counts[value] = counts.get(value, 0) + 1
    governor_text = ", ".join(f"{key}:{value}" for key, value in sorted(counts.items())) or "不可用"
    detail = "; ".join(errors + (["非 performance: " + ", ".join(non_performance)] if non_performance else []))
    cpu_labels = [cpu.get("slot", f"CPU{index}") for index, cpu in enumerate(cpus)]
    hardware_check = {
        "item": "CPU 硬件频率", "result": "采集失败" if hardware_errors else "参考",
        "current": "\n".join(f"{label}：{cpu.get('size', '不可用')}" for label, cpu in zip(cpu_labels, cpus)) or "—",
        "expected": "\n".join(f"{label}：{cpu.get('capacity', '不可用')}" for label, cpu in zip(cpu_labels, cpus)) or "—",
        "detail": "\n".join(hardware_errors + [
            f"{label}：{_frequency_comparison(cpu)}"
            for label, cpu in zip(cpu_labels, cpus)]) or "—"}
    policy_check = {
        "item": "CPU 当前调频策略", "result": ("异常" if policy and current_policy != "performance"
                                                   else "采集失败" if policy_errors else "通过"),
        "current": current_policy if policy else "—", "expected": "performance",
        "detail": "\n".join(([f"当前频率：{current.group(1).split('(')[0].strip()}"] if current else []) +
                            ([f"硬件频率范围：{limits.group(1).strip()}"] if limits else []) + policy_errors) or "—"}
    if non_performance:
        counts_text = ", ".join(f"{cpu}：{governor_values[cpu]}" for cpu in non_performance)
    else:
        counts_text = "已读取的在线 CPU 均符合"
    governor_check = {
        "item": "在线 CPU 调频策略", "result": ("异常" if non_performance else
                                                    "采集失败" if governor_errors else "通过"),
        "current": (f"{sum(value == 'performance' for value in governor_values.values())}/"
                    f"{len(governor_values)} 符合" if governor_values else "—"),
        "expected": "全部为 performance",
        "detail": "\n".join(([counts_text] if governor_values else []) + governor_errors) or "—"}
    return {"node": node, "status": status, "cpu": cpu_text,
            "current_frequency": current.group(1).strip() if current else "不可用",
            "policy": current_policy, "governors": governor_text,
            "detail": detail or "调频策略检查通过", "cpu_details": cpus,
            "governor_details": governor_values,
            "checks": [hardware_check, policy_check, governor_check]}


def _rows_from_results(targets, results):
    rows = []
    batch_size = len(COMMANDS)
    for index, target in enumerate(targets):
        batch = list(results[index * batch_size:(index + 1) * batch_size])
        batch += [{"rc": -1, "stderr": "无执行结果"}] * (batch_size - len(batch))
        node = str(getattr(target, "name", "") or getattr(target, "host", target))
        rows.append(_parse(node, batch[:batch_size]))
    return rows


def _width(text):
    return sum(0 if unicodedata.combining(c) else 2 if unicodedata.east_asian_width(c) in "WF" else 1
               for c in str(text))


def _wrap_cell(value, width):
    lines = []
    for paragraph in str(value).split("\n"):
        current = ""
        for char in paragraph:
            if current and _width(current + char) > width:
                lines.append(current)
                current = ""
            current += char
        lines.append(current)
    return lines


def _color_status(value, enabled):
    colors = {"通过": "32", "已开启": "32", "异常": "31", "未开启": "31", "采集失败": "31"}
    color = colors.get(value) if enabled else None
    return f"\033[{color}m{value}\033[0m" if color else value


def _table(row, use_color=False):
    columns = (("item", "检查维度", 18), ("result", "结果", 8),
               ("current", "当前值", 20), ("expected", "预期值", 20),
               ("detail", "详情", 36))
    widths = [column[2] for column in columns]

    def line(cells, color_result=False):
        return "| " + " | ".join(
            (_color_status(cell, use_color) if color_result and i == 1 else cell)
            + " " * (widths[i] - _width(cell)) for i, cell in enumerate(cells)) + " |"

    border = "+-" + "-+-".join("-" * width for width in widths) + "-+"
    lines = [border, line([label for _, label, _ in columns]), border]
    for check in row["checks"]:
        cells = [_wrap_cell(check.get(key, ""), width) for key, _, width in columns]
        for index in range(max(map(len, cells))):
            lines.append(line([cell[index] if index < len(cell) else "" for cell in cells],
                              color_result=True))
        lines.append(border)
    return "\n".join(lines)


def _request_from_args(args):
    return request_from_args(args, "cpu_perf_query")


def _failure_row(message):
    return _parse("目标选择", [{"rc": -1, "stderr": message}] * len(COMMANDS))


@register_feature("cpu_perf_query", target_type="cpu_os")
def _run_request(request, run_log=None):
    try:
        results = execute_commands(request, COMMANDS, run_log=run_log) or []
    except Exception as exc:
        return RunResult(
            feature=request.feature, ok=False,
            data={"rows": [_failure_row(str(exc))]}, errors=[str(exc)])
    rows = _rows_from_results(request.targets, results)
    passed = sum(row["status"] == "已开启" for row in rows)
    return RunResult(
        feature=request.feature,
        ok=bool(rows) and passed == len(rows),
        data={"rows": rows, "counts": dict(Counter(row["status"] for row in rows))},
        targets=list(results),
    )


def execute(args):
    log = RunLog(args, "CPU-perf-query")
    request = None
    try:
        request = _request_from_args(args)
    except Exception as exc:
        result = RunResult(
            feature="cpu_perf_query", ok=False,
            data={"rows": [_failure_row(str(exc))]}, errors=[str(exc)])
    else:
        result = run_feature(request, run_log=log)
        if not (result.data or {}).get("rows"):
            message = "; ".join(result.errors) or "执行失败"
            result.data = {**(result.data or {}), "rows": [_failure_row(message)]}
    rows = result.data["rows"]
    remote = request is not None and any(not target.is_local for target in request.targets)

    log.info("CPU 高性能调频策略查询（仅检查 governor，不代表完整 BIOS 配置或实际性能）")
    for row in rows:
        plain = f"节点：{row['node']}\n高性能调频配置：{row['status']}\n{_table(row)}"
        status = _color_status(row["status"], log.formatter.use_color)
        display = f"节点：{row['node']}\n高性能调频配置：{status}\n{_table(row, log.formatter.use_color)}"
        log.info_display(plain, display)
    if remote:
        counts = Counter(row["status"] for row in rows)
        log.info("节点汇总：" + "，".join(f"{status} {counts[status]}" for status in
                                          ("已开启", "未开启", "无法判断")))
    log.write_results(rows)
    passed = sum(row["status"] == "已开启" for row in rows)
    log.auto_details("CPU-perf-query", passed, len(rows))
    log.finish_log_dir()
    result.log_dir = str(log.path) if log.path is not None else None
    return 0 if result.ok else 1
