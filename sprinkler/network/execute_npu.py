"""NPU 命令集执行 —— 合并原 read_dev / write_dev / execute_npu 三个入口。

寄存器读写不再单独占用参数，直接在命令集里写 devmem 调用即可：

    # 读寄存器
    devmem 0x1234
    # 写 32bit
    devmem 0x1234 32 0x1

命令集格式：UTF-8 文本，一行一条命令；空行和以 # 开头的行忽略。

执行流程：
    1. 取命令集路径（-execute-npu <path>；也兼容 -file <path>；不用交互输入）
    2. 免密探测 npu0..npu7（ssh -o BatchMode=yes，不弹密码）
       - 全部不可达 -> 退出并提示先执行 -no-pass
       - 部分不可达 -> 打印可达/不可达清单，只在可达 NPU 上执行
    3. 各可达 NPU 并行，NPU 内部按行串行执行命令集
    4. 逐 NPU 汇总每一条命令的结果，完整输出落盘到 sprinkler_logs/execute_npu
"""

from __future__ import annotations

import io
import os
import shlex
import sys
import unicodedata
from contextlib import redirect_stdout
from dataclasses import dataclass, field, replace
from datetime import datetime
from pathlib import Path
from typing import List, Optional, Sequence, Tuple

from sprinkler.arguments import get_args
from sprinkler.base.ranges import parse_range
from sprinkler.cli_adapter import option_passed, request_from_args
from sprinkler.execution import RunResult, execute_commands, register_feature, run_feature
from sprinkler.logging import Colors
from sprinkler.utils.utils import default_log_root, read_text_command_file

# no_pass 模块在 ~/.ssh/config 里为每个设备写 Host npu<dev_id>，这里按默认 8 卡探测。
NPU_ALIAS_FORMAT = "npu{}"
DEFAULT_NPU_COUNT = 8

# 探测和下发都用仅密钥认证：BatchMode 禁止任何交互式提问，避免卡在密码输入。
SSH_OPTIONS = (
    "-o", "BatchMode=yes",
    "-o", "PasswordAuthentication=no",
    "-o", "ConnectTimeout=5",
    "-o", "StrictHostKeyChecking=no",
    "-o", "UserKnownHostsFile=/dev/null",
    "-o", "LogLevel=ERROR",
)

PROBE_TIMEOUT = 8
DEFAULT_COMMAND_TIMEOUT = 30
OUTPUT_PREVIEW_LINES = 6
TIMEOUT_ENV = "SPRINKLER_EXECUTE_NPU_TIMEOUT"

EXIT_OK = 0
EXIT_COMMAND_FAILED = 1
EXIT_CANNOT_RUN = 2


@dataclass
class CommandResult:
    """单条命令在单台 NPU 上的执行结果。"""

    index: int
    lineno: int
    command: str
    rc: int
    stdout: str = ""
    stderr: str = ""
    elapsed: float = 0.0
    timed_out: bool = False

    @property
    def ok(self) -> bool:
        return self.rc == 0 and not self.timed_out


@dataclass
class NpuExecution:
    """一台 NPU 上整份命令集的执行结果。"""

    alias: str
    results: List[CommandResult] = field(default_factory=list)
    elapsed: float = 0.0

    @property
    def ok_count(self) -> int:
        return sum(1 for item in self.results if item.ok)

    @property
    def fail_count(self) -> int:
        return sum(1 for item in self.results if not item.ok)


def _use_color() -> bool:
    if os.environ.get("NO_COLOR"):
        return False
    return sys.stdout.isatty()


def _c(text: str, color: str) -> str:
    return "{}{}{}".format(color, text, Colors.RESET) if _use_color() else text


def _display_width(text: str) -> int:
    """终端显示宽度：中文/全角按 2 列算，避免表格错位。"""
    width = 0
    for ch in text:
        if unicodedata.combining(ch):
            continue
        width += 2 if unicodedata.east_asian_width(ch) in {"W", "F"} else 1
    return width


def _pad(text: str, width: int, align: str = "left") -> str:
    """按显示宽度补齐到 width 列（文本需为纯文本，不含颜色转义）。"""
    gap = max(0, width - _display_width(text))
    return (" " * gap + text) if align == "right" else (text + " " * gap)


def _pad_colored(text: str, width: int, color: Optional[str], align: str = "right") -> str:
    """先按纯文本宽度补位，再染色，避免转义码干扰列宽。"""
    padded = _pad(text, width, align)
    return _c(padded, color) if color else padded


def _npu_aliases(ranks: Optional[Sequence[int]] = None) -> List[str]:
    """候选 NPU 别名：默认 npu0..npu7，若能解析到设备对则并入其 dev_id。"""
    ids = set(range(DEFAULT_NPU_COUNT))
    try:
        from sprinkler.config.host_device_pairs import get_host_and_device_pairs

        for key in get_host_and_device_pairs():
            try:
                dev_id = int(key)
            except (TypeError, ValueError):
                continue
            if dev_id >= 0:
                ids.add(dev_id)
    except Exception:
        # 取不到真实设备表时按默认 8 卡探测，不让探测阶段因此失败。
        pass
    if ranks:
        ids &= {int(rank) for rank in ranks}
    return [NPU_ALIAS_FORMAT.format(index) for index in sorted(ids)]


def _command_timeout() -> int:
    raw = os.environ.get(TIMEOUT_ENV, "")
    if raw.strip().isdigit() and int(raw) > 0:
        return int(raw)
    return DEFAULT_COMMAND_TIMEOUT


def _read_commands(path: Path) -> List[Tuple[int, str]]:
    """读命令集，返回 [(原始行号, 命令)]，跳过空行与 # 注释。"""
    commands: List[Tuple[int, str]] = []
    text = read_text_command_file(path)
    for lineno, raw in enumerate(text.splitlines(), 1):
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        commands.append((lineno, line))
    return commands


def _preview(text: str, limit: int = OUTPUT_PREVIEW_LINES) -> List[str]:
    """截取输出前若干非空行，避免一台 NPU 的日志刷屏。"""
    lines = [line.rstrip() for line in (text or "").strip().splitlines()]
    lines = [line for line in lines if line]
    if not lines:
        return []
    if len(lines) <= limit:
        return lines
    return lines[:limit] + ["...（另有 {} 行，完整输出见日志）".format(len(lines) - limit)]


def _write_logs(log_dir: Path, command_file: Path, executions: Sequence[NpuExecution]) -> None:
    """每台 NPU 一份完整日志 + 一份总览。"""
    log_dir.mkdir(parents=True, exist_ok=True)

    for execution in executions:
        lines = [
            "NPU: {}".format(execution.alias),
            "命令集: {}".format(command_file),
            "总耗时: {:.2f}s".format(execution.elapsed),
            "",
        ]
        for item in execution.results:
            lines.append("=" * 70)
            lines.append("[{}] 第 {} 行: {}".format(item.index, item.lineno, item.command))
            lines.append("rc={} 耗时={:.2f}s 超时={}".format(item.rc, item.elapsed, item.timed_out))
            lines.append("--- stdout ---")
            lines.append(item.stdout.rstrip())
            lines.append("--- stderr ---")
            lines.append(item.stderr.rstrip())
        (log_dir / "{}.log".format(execution.alias)).write_text(
            "\n".join(lines) + "\n", encoding="utf-8")

    total_commands = sum(len(item.results) for item in executions)
    total_failed = sum(item.fail_count for item in executions)
    summary = [
        "命令集: {}".format(command_file),
        "执行 NPU: {} 台".format(len(executions)),
        "命令条数: {}".format(max((len(item.results) for item in executions), default=0)),
        "执行总次数: {}，成功 {}，失败 {}".format(
            total_commands, total_commands - total_failed, total_failed
        ),
        "",
    ]
    for execution in executions:
        summary.append(
            "{:<8} 成功 {}/{}  耗时 {:.2f}s".format(
                execution.alias, execution.ok_count, len(execution.results), execution.elapsed
            )
        )
    (log_dir / "summary.txt").write_text("\n".join(summary) + "\n", encoding="utf-8")


def _print_probe_result(reachable: List[str], unreachable: List[Tuple[str, str]], total: int) -> None:
    print("[1/3] 免密探测（ssh -o BatchMode=yes npu0..npu{})".format(total - 1))
    if reachable:
        print("  {} 可达 {} 台: {}".format(
            _c("✔", Colors.GREEN), len(reachable), " ".join(reachable)))
    for alias, detail in unreachable:
        print("  {} 不可达 {}: {}".format(_c("✘", Colors.RED), alias, detail))
    print()


def _print_summary(executions: Sequence[NpuExecution], log_dir: Path, command_file: Path) -> None:
    print()
    print("=" * 78)
    print(_c("执行汇总", Colors.BOLD))
    print("=" * 78)
    print("  命令集: {}".format(command_file))
    col_npu, col_cmd, col_ok, col_fail, col_time = 8, 6, 6, 6, 9
    header = "  {} {} {} {} {}".format(
        _pad("NPU", col_npu),
        _pad("命令", col_cmd, "right"),
        _pad("成功", col_ok, "right"),
        _pad("失败", col_fail, "right"),
        _pad("耗时", col_time, "right"),
    )
    print(header)
    for execution in executions:
        failed = execution.fail_count
        print("  {} {} {} {} {}".format(
            _pad(execution.alias, col_npu),
            _pad(str(len(execution.results)), col_cmd, "right"),
            _pad(str(execution.ok_count), col_ok, "right"),
            _pad_colored(str(failed), col_fail, Colors.RED if failed else None),
            _pad("{:.2f}s".format(execution.elapsed), col_time, "right"),
        ))

    total_commands = sum(len(item.results) for item in executions)
    total_failed = sum(item.fail_count for item in executions)
    print("  合计: {} 台 NPU / {} 次执行 / 成功 {} / 失败 {}".format(
        len(executions), total_commands, total_commands - total_failed,
        _c(str(total_failed), Colors.RED) if total_failed else "0"))

    print()
    print(_c("逐 NPU 明细", Colors.BOLD))
    for execution in executions:
        head = "── {} {} {}/{} ──".format(
            execution.alias,
            _c("✔", Colors.GREEN) if execution.fail_count == 0 else _c("✘", Colors.RED),
            execution.ok_count,
            len(execution.results),
        )
        print(head)
        for item in execution.results:
            if item.ok:
                print("  [{}] {} {:.2f}s  {}".format(
                    item.index, _c("✔", Colors.GREEN), item.elapsed, item.command))
                for line in _preview(item.stdout):
                    print("        {}".format(line))
            else:
                reason = "超时" if item.timed_out else "rc={}".format(item.rc)
                print("  [{}] {} {:.2f}s  {}  ({})".format(
                    item.index, _c("✘", Colors.RED), item.elapsed, item.command, reason))
                for line in _preview(item.stderr):
                    print("        {}".format(line))
    print()
    print("完整日志: {}".format(log_dir))


def _target_aliases(target, request, ranks):
    """Resolve the NPU aliases visible from one CPU OS target."""
    if target.is_local:
        return _npu_aliases(ranks)
    from sprinkler.auto.bandwidth.planning.eid_pairs import collect_target_snapshot

    try:
        snapshot = collect_target_snapshot(target, request)
        ids = {int(item["rank"]) for item in
               (snapshot.inventory or {}).get("ranks") or []}
        ids.update(int(rank) for rank in snapshot.host_device_pairs)
    except Exception:
        ids = set(range(DEFAULT_NPU_COUNT))
    if ranks:
        ids &= {int(rank) for rank in ranks}
    return [NPU_ALIAS_FORMAT.format(rank) for rank in sorted(ids)]


def _ssh_command(alias, remote_command):
    return shlex.join(["ssh", *SSH_OPTIONS, alias, str(remote_command or "")])


def _execution_from_results(alias, commands, results, timeout):
    execution = NpuExecution(alias=alias)
    for (lineno, command), result in zip(commands, results or []):
        timed_out = result.get("error_type") == "timeout"
        rc = 124 if timed_out else int(result.get("rc") or 0)
        stderr = str(result.get("stderr") or "")
        if timed_out and not stderr:
            stderr = "命令超时（{}s）".format(timeout)
        execution.results.append(CommandResult(
            index=len(execution.results) + 1, lineno=lineno, command=command, rc=rc,
            stdout=str(result.get("stdout") or ""), stderr=stderr,
            elapsed=float(result.get("elapsed") or 0.0), timed_out=timed_out))
    execution.elapsed = sum(item.elapsed for item in execution.results)
    return execution


def _failed_execution(alias, commands, message):
    execution = NpuExecution(alias=alias)
    for index, (lineno, command) in enumerate(commands, 1):
        execution.results.append(CommandResult(
            index=index, lineno=lineno, command=command, rc=125, stderr=message))
    return execution


def _probe_units(request, units):
    if not units:
        return []
    probe_request = replace(
        request, targets=tuple(target for target, _alias in units), timeout=PROBE_TIMEOUT + 2)
    commands = [[_ssh_command(alias, "true")] for _target, alias in units]
    try:
        results = execute_commands(probe_request, commands) or []
    except Exception as exc:
        results = [{"ok": False, "stderr": str(exc)} for _ in units]
    if len(results) < len(units):
        results.extend({"ok": False, "stderr": "SSH probe returned no result"}
                       for _ in range(len(units) - len(results)))
    return list(zip(units, results))


def _run_unified(request):
    raw = str(request.options.get("command_file") or "").strip()
    if raw.lower() == "none":
        raw = ""
    if not raw:
        message = "未指定命令集路径，请用 -execute-npu <命令集路径> 或 -file <命令集路径>"
        print(_c("[FAIL] " + message, Colors.RED))
        return EXIT_CANNOT_RUN
    command_file = Path(raw).expanduser()
    if not command_file.is_file():
        message = "命令集文件不存在: {}".format(command_file)
        print(_c("[FAIL] " + message, Colors.RED))
        return EXIT_CANNOT_RUN
    commands = _read_commands(command_file)
    if not commands:
        print(_c("[FAIL] 命令集为空或只有注释: {}".format(command_file), Colors.RED))
        return EXIT_CANNOT_RUN

    rank_text = str(request.options.get("rank") or "").strip()
    try:
        ranks = parse_range(rank_text) if rank_text else None
    except ValueError as exc:
        print(_c("[FAIL] -rank 参数非法: {}".format(exc), Colors.RED))
        return EXIT_CANNOT_RUN

    states = []
    units = []
    for target in request.targets:
        aliases = _target_aliases(target, request, ranks)
        state = {"target": target, "aliases": aliases, "reachable": [], "executions": []}
        states.append(state)
        units.extend((target, alias) for alias in aliases)
    if not units:
        print(_c("[FAIL] -rank {} 未匹配到任何 NPU（候选: npu0..npu7）".format(
            rank_text), Colors.RED))
        return EXIT_CANNOT_RUN

    print("=" * 78)
    print(_c("NPU 命令集执行", Colors.BOLD))
    print("=" * 78)
    print("  命令集: {} （{} 条命令）".format(command_file, len(commands)))
    print("  目标 CPU OS: {} 台".format(len(request.targets)))
    print("  目标 NPU: {} 台".format(len(units)))
    print()

    probes = _probe_units(request, units)
    reachable_units = []
    for (target, alias), result in probes:
        state = next(item for item in states if item["target"] is target)
        detail = str(result.get("stderr") or result.get("stdout") or
                     result.get("error_type") or "SSH探测失败").strip()
        if "Could not resolve hostname" in detail:
            detail = "{}（远端 ~/.ssh/config 中没有该别名，需先在目标上执行 -no-pass）".format(
                detail)
        if result.get("ok"):
            state["reachable"].append(alias)
            reachable_units.append((target, alias))
        else:
            state["unreachable"] = state.get("unreachable", [])
            state["unreachable"].append((alias, detail))

    for state in states:
        unreachable = state.get("unreachable", [])
        _print_probe_result(state["reachable"], unreachable, len(state["aliases"]))
        if not state["reachable"]:
            print(_c("[FAIL] {} 台 NPU 全部无法免密登录，未执行任何命令。".format(
                len(state["aliases"])), Colors.RED))
            print("       请在目标 CPU OS 上先执行: {}".format(
                _c("sprinkler -no-pass", Colors.YELLOW)))
        elif unreachable:
            print("  {} 仅在 {} 台可达 NPU 上执行。".format(
                _c("部分不可达:", Colors.YELLOW), len(state["reachable"])))
        print()
    if not reachable_units:
        return EXIT_CANNOT_RUN

    print("[2/3] 并行执行（每台 NPU 按行执行，单条超时 {}s）".format(request.timeout))
    command_lists = [
        [_ssh_command(alias, "bash -lc {}".format(shlex.quote(command)))
         for _lineno, command in commands]
        for _target, alias in reachable_units
    ]
    run_request = replace(
        request, targets=tuple(target for target, _alias in reachable_units))
    try:
        flat_results = execute_commands(run_request, command_lists) or []
    except Exception as exc:
        flat_results = [
            {"ok": False, "rc": 125, "stderr": str(exc)}
            for _unit in reachable_units for _command in commands
        ]

    offset = 0
    for target, alias in reachable_units:
        chunk = list(flat_results[offset:offset + len(commands)])
        offset += len(commands)
        if len(chunk) != len(commands):
            chunk = chunk + [{"ok": False, "rc": 125,
                              "stderr": "命令结果数量异常"} for _ in range(len(commands) - len(chunk))]
        execution = _execution_from_results(alias, commands, chunk, request.timeout)
        state = next(item for item in states if item["target"] is target)
        state["executions"].append(execution)
    print("  完成。")

    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    log_root = default_log_root() / "execute_npu" / stamp
    all_ok = True
    for state in states:
        executions = state["executions"]
        if not state["reachable"]:
            all_ok = False
            continue
        target_log_dir = (log_root / _safe_label(state["target"].label())
                          if len(request.targets) > 1 else log_root)
        _write_logs(target_log_dir, command_file, executions)
        print("[3/3] 汇总")
        _print_summary(executions, target_log_dir, command_file)
        if not all(item.fail_count == 0 for item in executions):
            all_ok = False
    return EXIT_OK if all_ok else EXIT_COMMAND_FAILED


def execute_npu(args=None, timeout=None) -> int:
    """Compatibility wrapper around the shared request handler."""
    args = args if args is not None else get_args()
    raw = getattr(args, "execute_npu", None)
    if raw is None:
        # 参数未出现在命令行，直接调用本函数时不做任何事。
        return EXIT_OK
    try:
        request = _request_from_args(args)
        if timeout is not None:
            request = replace(request, timeout=int(timeout))
        result = run_feature(request)
    except Exception as exc:
        print(_c("[FAIL] {}".format(exc), Colors.RED))
        return EXIT_CANNOT_RUN
    output = (result.data or {}).get("output", "")
    if output:
        sys.stdout.write(output)
    for error in result.errors:
        print(_c("[FAIL] {}".format(error), Colors.RED))
    return int((result.data or {}).get(
        "rc", EXIT_OK if result.ok else EXIT_COMMAND_FAILED))


def _command_file_from_args(args) -> str:
    raw = getattr(args, "execute_npu", None)
    if raw is not None and str(raw).strip():
        return str(raw).strip()
    file_path = getattr(args, "file", None)
    if file_path:
        return str(file_path).strip()
    # 用户可能把命令集文件误放到通用 -cmd；只在它是唯一的已存在文件时兼容。
    commands = [str(value).strip() for value in (getattr(args, "cmd", None) or [])
                if str(value).strip()]
    if len(commands) == 1 and Path(commands[0]).expanduser().is_file():
        return commands[0]
    return ""


def _request_from_args(args):
    options = {"command_file": _command_file_from_args(args)}
    rank = str(getattr(args, "rank", "") or "").strip()
    if rank and (rank != "0-7" or option_passed("-rank")):
        options["rank"] = rank
    kwargs = {}
    if not option_passed("-timeout"):
        kwargs["timeout"] = _command_timeout()
    return request_from_args(
        args, "execute_npu", options=options, **kwargs)


@register_feature(
    "execute_npu", target_type="cpu_os", supports_local=True,
    option_names=("command_file", "rank"), connection_type="ssh_os",
    default_timeout=DEFAULT_COMMAND_TIMEOUT)
def _run_request(request, run_log=None):
    output = io.StringIO()
    with redirect_stdout(output):
        rc = _run_unified(request)
    errors = []
    if rc != EXIT_OK:
        errors = [line.strip().removeprefix("[FAIL] ")
                  for line in output.getvalue().splitlines() if "[FAIL]" in line]
        if not errors:
            errors = [f"execute_npu exited with {rc}"]
    return RunResult(
        feature=request.feature, ok=rc == EXIT_OK,
        data={"rc": rc, "output": output.getvalue()},
        errors=errors,
    )


def _safe_label(label):
    return "".join(ch if ch.isalnum() or ch in "._-" else "_" for ch in str(label or "target"))


def execute_npu_request(args):
    """Run the local execute-npu entry through the unified request pipeline."""
    try:
        request = _request_from_args(args)
    except Exception as exc:
        print(f"[FAIL] {exc}")
        return EXIT_CANNOT_RUN
    result = run_feature(request)
    output = (result.data or {}).get("output", "")
    if output:
        sys.stdout.write(output)
    for error in result.errors:
        print(f"[FAIL] {error}")
    return int((result.data or {}).get("rc", EXIT_OK if result.ok else EXIT_COMMAND_FAILED))
#（注：内容由AI生成）
