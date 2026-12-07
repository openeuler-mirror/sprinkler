"""分bin检查：通过 npu-smi info -t board 读取 Board ID"""

import os
import re
from concurrent.futures import ThreadPoolExecutor

from sprinkler.auto.base.check_result import CheckResult
from sprinkler.auto.base.env_check_utils import run_local, run_remote
from sprinkler.base.log import RunLog
from sprinkler.base.ranges import parse_range
from sprinkler.connect.connection_runner import create_runner
from sprinkler.connect.targets import TargetContext

BOARD_CMD_PREFIX = "npu-smi info -t board -i"


def extract_board_id(line: str) -> str:
    """从 'Board ID : 0x29' 或 'Board ID : NA' 行提取值，排除 Main Board ID 行"""
    if "Main Board" in line:
        return ""
    m = re.search(r'Board ID\s*:\s*(\S+)', line)
    return m.group(1) if m else ""


def parse_device(stdout: str, device_index: int) -> tuple[str, str]:
    """解析单个设备的Board ID，返回 (id_value, detail_str)"""
    for line in stdout.splitlines():
        bid = extract_board_id(line)
        if bid:
            return bid, f"设备{device_index}: {bid}"
    return "", f"设备{device_index}: 无"


def check_local(device_count: int = 8, *, ranks: list[int] | None = None) -> CheckResult:
    """本机分bin检查"""
    return _build_check(
        range(device_count) if ranks is None else ranks,
        lambda i: run_local(f"{BOARD_CMD_PREFIX} {i}"),
        require_consistent=ranks is not None,
    )


def check_remote(runner, target, device_count: int = 8, *, ranks: list[int] | None = None) -> CheckResult:
    """远程分bin检查"""
    return _build_check(
        range(device_count) if ranks is None else ranks,
        lambda i: (
            lambda res: (res.get("rc", -1), res.get("stdout", ""), res.get("stderr", ""))
        )(run_remote(runner, target, f"{BOARD_CMD_PREFIX} {i}")),
        require_consistent=ranks is not None,
    )


def _build_check(ranks, stdout_getter, *, require_consistent: bool = False) -> CheckResult:
    """通用分bin检查逻辑，stdout_getter(index) -> (rc, stdout, stderr)"""
    checked_count = 0
    details = []
    has_na = False
    board_ids = set()
    valid_count = 0
    device_count = len(ranks)
    for i in ranks:
        try:
            rc, stdout, stderr = stdout_getter(i)
        except Exception as exc:
            if not require_consistent:
                raise
            rc, stdout, stderr = -1, "", str(exc)
        if rc != 0:
            details.append(f"设备{i}: 失败")
            if require_consistent and stderr:
                details[-1] += f" ({stderr.strip()})"
            continue
        bid, detail = parse_device(stdout, i)
        checked_count += 1
        details.append(detail)
        if bid.upper() == "NA":
            has_na = True
        elif bid:
            board_ids.add(bid)
            valid_count += 1

    all_valid = checked_count == device_count and not has_na
    msg = f"已检查 {checked_count}/{device_count} 个设备 ({'; '.join(details)})"
    if require_consistent:
        all_valid = valid_count == device_count and len(board_ids) == 1
        msg = f"有效 Board ID {valid_count}/{device_count} ({'; '.join(details)})"
        if len(board_ids) > 1:
            msg += "，Board ID 不一致"
    return CheckResult("分bin检查", all_valid, msg)


def execute(args):
    log = RunLog(args, "NPU-bin-check")
    try:
        ranks = parse_range(args.rank)
        if not ranks:
            raise ValueError("-rank 至少需要指定一个 NPU 编号")
    except ValueError as exc:
        return log.fail_error("NPU-bin-check", exc)
    remote = any(str(getattr(args, key, "") or "").strip()
                 for key in ("ip", "xlsx", "node", "sp", "ca", "remote_plan"))
    remote = remote or bool(os.environ.get("SPRINKLER_REMOTE_PLAN_B64", "").strip())
    if remote:
        try:
            targets = TargetContext(args).get_targets("cpu_os")
            if not targets:
                raise ValueError("未选择 CPU OS 节点")
            runner = create_runner(args, connection_type="ssh_os")
            with ThreadPoolExecutor(max_workers=min(len(targets), 16)) as pool:
                results = list(pool.map(
                    lambda target: check_remote(runner, target, ranks=ranks), targets
                ))
            nodes = [getattr(target, "host", str(target)) for target in targets]
        except Exception as exc:
            return log.fail_error("NPU-bin-check", exc)
    else:
        nodes = ["localhost"]
        results = [check_local(ranks=ranks)]

    rows = []
    for node, result in zip(nodes, results):
        report = log.ok if result.status else log.fail
        report(f"{node}: {result.message}")
        rows.append({"node": node, "check": result.name,
                     "status": "通过" if result.status else "异常", "detail": result.message})
    passed = sum(result.status for result in results)
    log.write_results(rows)
    log.auto_details("NPU-bin-check", passed, len(rows))
    log.finish_log_dir()
    return int(passed != len(rows))


