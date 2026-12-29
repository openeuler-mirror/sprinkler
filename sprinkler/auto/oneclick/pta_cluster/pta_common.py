"""
PTA测试公共模块
单机/集群测试共享的工具函数、常量和数据结构
"""

import re
import shlex
import subprocess
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional

from sprinkler.config.config_manager import PtaConfigManager
from sprinkler.utils.env_setup import (
    build_env_script,
    resolve_cann_path as _resolve_cann_path,
)

TEST_SCRIPT_MAP = {
    "allreduce": "test_allreduce.py",
    "alltoall": "test_all2all.py",
    "gpt": "test_gpt.py",
}

VALID_TEST_TYPES = tuple(TEST_SCRIPT_MAP.keys())

@dataclass
class RankResult:
    success_ranks: list[int] = field(default_factory=list)
    failed_ranks: list[int] = field(default_factory=list)
    device_set_count: int = 0
    init_count: int = 0

class OutputParser:
    DEVICE_DONE_PATTERN = re.compile(r"npu:(\d+).*set device done")
    INIT_SUCCESS_PATTERN = re.compile(r"Rank\s+(\d+)\s+成功初始化进程组")
    EXEC_FAIL_PATTERN = re.compile(r"Rank\s+(\d+)\s+执行失败")
    GPT_DEVICE_PATTERN = re.compile(r"Device:")
    GPT_RESULT_PATTERN = re.compile(r"^Device:\s*\d+\s*,")
    ALLTOALL_TENSOR_PATTERN = re.compile(r"tensor\(\[.*\].*device='npu:(\d+)")
    ALLREDUCE_VALUE_PATTERN = re.compile(r"Hccl:.*tensor\(\[([0-9.]+)\]")

    def parse_line(self, line: str, test_type: str, result: RankResult) -> Optional[str]:
        m = self.DEVICE_DONE_PATTERN.search(line)
        if m:
            result.device_set_count += 1
            return None

        m = self.INIT_SUCCESS_PATTERN.search(line)
        if m:
            rank_num = int(m.group(1))
            result.success_ranks.append(rank_num)
            return f"  ✓ Rank {rank_num} 初始化成功"

        m = self.EXEC_FAIL_PATTERN.search(line)
        if m:
            rank_num = int(m.group(1))
            result.failed_ranks.append(rank_num)
            return f"  ✗ Rank {rank_num} 执行失败"

        if test_type == "gpt" and self.GPT_DEVICE_PATTERN.search(line):
            # 结果行由结束时 _display_gpt_results 汇总成表格，这里只转发报错等其它设备日志
            if self.GPT_RESULT_PATTERN.match(line.strip()):
                return None
            return f"  {line.strip()}"

        if test_type == "alltoall":
            m = self.ALLTOALL_TENSOR_PATTERN.search(line)
            if m:
                device_num = m.group(1)
                values_m = re.search(r"tensor\(\[([^\]]+)\]", line)
                tensor_values = values_m.group(1) if values_m else ""
                return f"  Device {device_num}: {tensor_values}"

        if test_type == "allreduce":
            m = self.ALLREDUCE_VALUE_PATTERN.search(line)
            if m:
                return f"  结果值: {m.group(1)}"

        return None

def build_torchrun_script(conda_env: str, cann_path: str,
                          torchrun_args: list[str]) -> str:
    body = [
        "export ASCEND_LAUNCH_BLOCKING=1",
        'exec "$python_exe" -m torch.distributed.run '
        + " ".join(shlex.quote(str(arg)) for arg in torchrun_args),
    ]
    return build_env_script(conda_env, cann_path, body=body)


def resolve_cann_path(args, run_log=None) -> str:
    """解析 -cann-path；未显式指定且默认路径不存在时回退旧的 ENV_PATH 配置。"""
    def _legacy_env_path():
        try:
            return PtaConfigManager().get_env_path()
        except Exception:
            return None

    try:
        return _resolve_cann_path(
            str(getattr(args, "cann_path", "") or ""),
            fallback=_legacy_env_path,
        )
    except ValueError as exc:
        if run_log is not None:
            run_log.fail(str(exc))
        raise


def _run_env_script(conda_env: str, cann_path: str, body: list[str],
                    timeout: int) -> subprocess.CompletedProcess:
    script = build_env_script(conda_env, cann_path, body=body)
    return subprocess.run(["bash", "-c", script], capture_output=True,
                          text=True, timeout=timeout)


def detect_npu_device_count(conda_env: str = "", cann_path: str = "") -> int:
    if conda_env or cann_path:
        try:
            result = _run_env_script(
                conda_env, cann_path,
                ['"$python_exe" -c "import torch, torch_npu; print(torch.npu.device_count())"'],
                timeout=120,
            )
            if result.returncode == 0:
                for line in reversed(result.stdout.splitlines()):
                    line = line.strip()
                    if line.isdigit():
                        return int(line)
        except Exception:
            pass
        return 0
    try:
        import torch
        import torch_npu
        return torch.npu.device_count()
    except Exception:
        return 0

def resolve_test_script(test_type: str, script_path: Optional[str] = None) -> Path:
    if test_type not in TEST_SCRIPT_MAP:
        raise ValueError(f"不支持的测试类型: {test_type}")
    script_name = TEST_SCRIPT_MAP[test_type]
    if script_path:
        p = Path(script_path)
    else:
        p = Path(__file__).resolve().parent / script_name

    if not p.exists():
        raise FileNotFoundError(f"测试脚本不存在: {p}")
    return p

def validate_results_text(test_type: str, content: str, expected_count: int) -> Optional[str]:
    if test_type == "alltoall":
        tensor_lines = re.findall(r"tensor\(\[([0-9.,\s]+)\]", content)
        if not tensor_lines:
            return "未检测到tensor输出"
        incorrect = sum(
            1 for vals in tensor_lines
            if len([v.strip() for v in vals.split(",") if v.strip()]) != expected_count
        )
        if incorrect > 0:
            correct = len(tensor_lines) - incorrect
            return f"tensor值不正确 (期望{expected_count}个值, 实际{correct}/{len(tensor_lines)}个正确)"
        return None

    if test_type == "allreduce":
        values = re.findall(r"tensor\(\[([0-9.]+)", content)
        if not values:
            return "未检测到tensor结果输出"
        for v in values:
            v_clean = v.rstrip('0').rstrip('.')
            expected_str = str(expected_count)
            if v_clean == expected_str or v == expected_str or v == f"{expected_count}.0":
                return None
        return f"结果值不匹配 (期望{expected_count}, 实际: {values})"

    return None


def validate_results(test_type: str, log_file: Path, expected_count: int) -> Optional[str]:
    if not log_file.exists():
        return "日志文件不存在"
    content = log_file.read_text(encoding="utf-8", errors="replace")
    return validate_results_text(test_type, content, expected_count)


GPT_RESULT_LINE_RE = re.compile(
    r"Device:\s*(\d+),\s*(?:总耗时|StepTime):\s*([\d.]+),\s*"
    r"(?:传输耗时|H2DTime):\s*([\d.]+),\s*"
    r"(?:计算耗时|ComputingTime):\s*([\d.]+)"
    r"(?:,\s*(?:核心频率|AicoreFreq):\s*(\S+),\s*"
    r"(?:当前频率|AicoreCurFreq):\s*(\S+),\s*"
    r"(?:温度|Temp):\s*(\S+),\s*"
    r"(?:功率|Power):\s*(\S+))?"
)


def parse_gpt_results(content: str, node_name: str = "") -> list[dict]:
    rows = []
    for line in content.splitlines():
        match = GPT_RESULT_LINE_RE.search(line)
        if not match:
            continue
        row = {
            "device": int(match.group(1)),
            "step_time": match.group(2),
            "h2d_time": match.group(3),
            "computing_time": match.group(4),
            "aicore_freq": match.group(5) or "N/A",
            "aicore_curfreq": match.group(6) or "N/A",
            "temperature": match.group(7) or "N/A",
            "power": match.group(8) or "N/A",
        }
        if node_name:
            row["node"] = node_name
        rows.append(row)
    return rows


def format_gpt_table(results: list[dict], multi_node: bool = False) -> list[str]:
    if not results:
        return []
    if multi_node:
        results = sorted(results, key=lambda row: (row.get("node", ""), row["device"]))
        sep = "+" + "+".join(["-" * 12, "-" * 8, "-" * 12, "-" * 12, "-" * 12,
                              "-" * 12, "-" * 12, "-" * 10, "-" * 10]) + "+"
        lines = [sep,
                 "| {:<10} | {:<4} | {:<6} | {:<6} | {:<6} | {:<6} | {:<6} | {:<6} | {:<6} |".format(
                     "节点", "设备ID", "总耗时(s)", "传输耗时", "计算耗时", "核心频率", "当前频率", "温度(℃)", "功率(W)"),
                 sep]
        for r in results:
            lines.append("| {:<10} | {:>6} | {:>9} | {:>10} | {:>10} | {:>10} | {:>10} | {:>8} | {:>8} |".format(
                r.get("node", ""), r["device"], r["step_time"], r["h2d_time"], r["computing_time"],
                r["aicore_freq"], r["aicore_curfreq"], r["temperature"], r["power"]))
        lines.append(sep)
        return lines
    results = sorted(results, key=lambda row: row["device"])
    sep = "+" + "+".join(["-" * 8, "-" * 12, "-" * 12, "-" * 12,
                          "-" * 12, "-" * 12, "-" * 10, "-" * 10]) + "+"
    lines = [sep,
             "| {:<4} | {:<6} | {:<6} | {:<6} | {:<6} | {:<6} | {:<6} | {:<6} |".format(
                 "设备ID", "总耗时(s)", "传输耗时", "计算耗时", "核心频率", "当前频率", "温度(℃)", "功率(W)"),
             sep]
    for r in results:
        lines.append("| {:>6} | {:>9} | {:>10} | {:>10} | {:>10} | {:>10} | {:>8} | {:>8} |".format(
            r["device"], r["step_time"], r["h2d_time"], r["computing_time"],
            r["aicore_freq"], r["aicore_curfreq"], r["temperature"], r["power"]))
    lines.append(sep)
    return lines


def check_torchrun(conda_env: str = "", cann_path: str = "") -> None:
    try:
        result = _run_env_script(
            conda_env, cann_path,
            ['"$python_exe" -m torch.distributed.run --help >/dev/null 2>&1'],
            timeout=30,
        )
    except (FileNotFoundError, subprocess.TimeoutExpired):
        raise RuntimeError("torchrun命令未找到")
    if result.returncode != 0:
        lines = (result.stderr or result.stdout or "").strip().splitlines()
        detail = f": {lines[-1]}" if lines else ""
        raise RuntimeError(f"torchrun命令未找到{detail}")

def fail_and_finish(log, total: int = 1) -> int:
    """输出失败汇总并结束日志目录，返回 1。"""
    log.auto_details(log.check_id, 0, total)
    log.finish_log_dir()
    return 1


def build_pta_config(args) -> "PtaClusterConfig":
    from sprinkler.auto.oneclick.pta_cluster.models import PtaClusterConfig
    return PtaClusterConfig(
        test_type=getattr(args, "op_type", "alltoall"),
        master_port=int(getattr(args, "master_port", 20022)),
        timeout=int(getattr(args, "timeout", 60)),
        nproc_per_node=int(getattr(args, "nproc_per_node", 0)) or None,
        script_path=getattr(args, "script_path", None),
        conda_env=getattr(args, "conda_env", None),
    )
