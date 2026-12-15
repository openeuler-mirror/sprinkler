"""SVM 打流入口：参数校验、单机/多机分发。"""

import os
import traceback

from sprinkler.auto.bandwidth.common import has_target_selector
from sprinkler.auto.bandwidth.svm.binary import _ensure_executable, _resolve_svm_path
from sprinkler.auto.bandwidth.svm.local import _run_local
from sprinkler.auto.bandwidth.svm.os_mesh import run_os_mesh
from sprinkler.auto.bandwidth.svm.output import SECTION_PRE_CHECK
from sprinkler.base.log import RunLog
from sprinkler.base.ranges import parse_range
from sprinkler.utils.utils import argv_has_flag

CHECK_ID = "svm_bandwidth"


def _is_multi_machine(args):
    """多机打流判定: 指定了任意目标选择参数（-node/-xlsx/-sp/-ca/-ip）即走多机。

    结构化 -node/未显式 -xlsx 时由 TargetContext/TargetSelector 读取默认目录
    sprinkler_config/superpod_<sp>.xlsx。多机目标统一按 OS mesh 调度：目标是
    远端 OS（不含本机），本机始终作为源 OS 插入最前面参与打流。
    """
    return has_target_selector(args)


def _resolve_pairs(args, device_num, allow_same=False):
    """Return directed (source, destination) pairs from -pair, or None for full mesh.

    Same device index is invalid for local P2P but valid for multi-machine
    traffic (source and destination are on different machines).
    """
    spec = str(getattr(args, "pair_spec", "") or "").strip()
    if not spec:
        return None
    from sprinkler.auto.bandwidth.common import parse_pair_spec
    try:
        raw_pairs = parse_pair_spec(spec)
    except ValueError as exc:
        raise ValueError(f"-pair 格式错误: {exc}") from exc
    pairs = []
    seen = set()
    for source, destination in raw_pairs:
        if source == destination and not allow_same:
            raise ValueError(f"-pair {source}-{destination}: 源和目的不能是同一张卡")
        if not (0 <= source < device_num and 0 <= destination < device_num):
            raise ValueError(
                f"-pair {source}-{destination}: 卡号必须在 0-{device_num - 1} 范围内")
        if (source, destination) in seen:
            continue
        seen.add((source, destination))
        pairs.append((source, destination))
    if not pairs:
        raise ValueError("-pair 没有有效卡对")
    return pairs


def _rank_is_explicit(args):
    spec = str(getattr(args, "rank", "") or "").strip()
    return argv_has_flag("-rank") or spec not in ("", "0-7")


def _resolve_ranks(args, device_num):
    """Return the cards to test from the shared -rank option.

    argparse defaults -rank to '0-7', so the value alone cannot distinguish
    "user passed it" from the default; reuse urma-bandwidth's argv check.
    Without an explicit -rank, keep the legacy behavior of using every card.
    """
    if not _rank_is_explicit(args):
        return list(range(device_num))
    spec = str(getattr(args, "rank", "") or "").strip()
    try:
        ranks = sorted(parse_range(spec))
    except ValueError as exc:
        raise ValueError(f"-rank 格式错误: {exc}") from exc
    if not ranks:
        return list(range(device_num))
    invalid = [rank for rank in ranks if not 0 <= rank < device_num]
    if invalid:
        raise ValueError(
            f"-rank {spec} 超出 -device-num 范围 0-{device_num - 1}")
    return ranks


def svm_bandwidth(args):
    run_log = RunLog(args, CHECK_ID)
    run_log.info(SECTION_PRE_CHECK)
    run_log.info(f"log_dir={run_log.path or 'disabled'}")
    try:
        _svm_bandwidth_run(args, run_log)
    finally:
        if run_log.path is not None:
            run_log.info(f"详细过程信息请看 {run_log.path}")
        else:
            run_log.info("详细过程信息请看 run.log（日志目录未启用，可加 -show-output 查看完整输出）")


def _svm_bandwidth_run(args, run_log):
    verbose = bool(getattr(args, "show_output", False))

    raw_svm_path = getattr(args, "svm_path", None)
    raw_cann_path = str(getattr(args, "cann_path", "") or "").strip()
    cann_path = (os.path.abspath(os.path.expanduser(raw_cann_path))
                 if raw_cann_path else raw_cann_path)
    args.cann_path = cann_path
    svm_path, path_error = _resolve_svm_path(raw_svm_path)
    if path_error:
        run_log.fail(f"错误: {path_error}")
        return
    if str(raw_svm_path).strip() != svm_path:
        run_log.info(f"svm_path: {raw_svm_path} -> {svm_path}")
    args.svm_path = svm_path
    chmod_changed, chmod_error = _ensure_executable(svm_path)
    if chmod_error:
        run_log.fail(f"错误: {chmod_error}")
        return
    if chmod_changed:
        run_log.info(f"svm_path 缺少执行权限，已 chmod +x: {svm_path}")
    if not os.path.isfile(cann_path):
        run_log.fail(f"错误: cann source 文件不存在 -> {cann_path}")
        return

    device_num = int(getattr(args, "device_num", 8) or 0)
    multi_machine = _is_multi_machine(args)
    try:
        pairs = _resolve_pairs(args, device_num, allow_same=multi_machine)
        if pairs is not None:
            if _rank_is_explicit(args):
                run_log.info("提示: 已指定 -pair，-rank 已忽略")
            ranks = sorted({card for pair in pairs for card in pair})
        else:
            ranks = _resolve_ranks(args, device_num)
    except ValueError as exc:
        run_log.fail(f"错误: {exc}")
        return
    if ranks != list(range(device_num)):
        run_log.info(f"打流卡: {','.join(str(rank) for rank in ranks)}"
                     f"（共 {len(ranks)} 张）")

    try:
        if multi_machine:
            run_os_mesh(args, run_log, verbose, pairs, ranks)
        else:
            _run_local(args, run_log, verbose, device_num, pairs, ranks)
    except Exception as exc:
        run_log.fail(f"错误: {exc}")
        run_log.detail(traceback.format_exc())
