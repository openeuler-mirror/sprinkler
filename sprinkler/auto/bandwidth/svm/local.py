"""单机（框内）SVM 打流的调度与执行。"""

import subprocess

from sprinkler.auto.bandwidth.common.utils import grouped
from sprinkler.auto.bandwidth.svm.commands import case_timeout, local_run_script
from sprinkler.auto.bandwidth.svm.multi import terminate_process
from sprinkler.auto.bandwidth.svm.output import (
    ERROR_PREVIEW_LIMIT,
    SECTION_CASE_RUN,
    SECTION_SUMMARY,
    _pair_text,
    _stream_output,
)
from sprinkler.auto.bandwidth.svm.schedule import (
    greedy_disjoint_groups,
    normalized_cards,
    round_robin_pairs,
)

_GROUP_MODE_DESC = {"mode1": "按 NPU", "mode2": "互斥卡对", "mode3": "全部并发"}


def _full_mesh_pairs(ranks, single=False):
    """All directed pairs over a normalized card list (-single: one direction)."""
    ranks = list(ranks)
    if single:
        return [(ranks[left], ranks[right])
                for left in range(len(ranks))
                for right in range(left + 1, len(ranks))]
    return [(source, destination)
            for source in ranks
            for destination in ranks
            if source != destination]


def _dedupe_undirected(pairs):
    """Keep the first direction for each card pair (used by -single)."""
    seen = set()
    result = []
    for source, destination in pairs:
        key = (min(source, destination), max(source, destination))
        if key in seen:
            continue
        seen.add(key)
        result.append((source, destination))
    return result


def _local_groups(cards, pairs, mode, single=False):
    """Split local pairs into concurrent groups according to -svm-mode.

    mode1 : one group per source card, all its destinations run together.
    mode2 : rounds of pairs that never share a card; a full mesh is split by
            round-robin factorization plus the reversed rounds (14 rounds of
            4 cases for 8 cards), with -single only the forward rounds (28).
    mode3 : every pair launched in a single group.
    """
    ranks = normalized_cards(cards)
    if single and pairs is not None:
        pairs = _dedupe_undirected(pairs)
    if mode == "mode3":
        groups = [pairs if pairs is not None else _full_mesh_pairs(ranks, single)]
    elif mode == "mode2":
        if pairs is None:
            forward = [[(ranks[source], ranks[destination])
                        for source, destination in group]
                       for group in round_robin_pairs(len(ranks))]
            if single:
                groups = forward
            else:
                groups = forward + [
                    [(destination, source) for source, destination in group]
                    for group in forward]
        else:
            groups = greedy_disjoint_groups(pairs)
    elif pairs is None:
        groups = list(grouped(_full_mesh_pairs(ranks, single),
                              lambda pair: pair[0]).values())
    else:
        groups = list(grouped(pairs, lambda pair: pair[0]).values())
    return [group for group in groups if group]


def _group_text(group):
    sources = {source for source, _ in group}
    if len(sources) == 1:
        source = next(iter(sources))
        destinations = ", ".join(f"NPU{destination}" for _, destination in group)
        return f"NPU{source}->{destinations}"
    return ", ".join(f"NPU{source}->NPU{destination}"
                     for source, destination in group)


def _run_local(args, run_log, verbose, device_num, pairs, ranks=None):
    mode = getattr(args, "svm_mode", "mode2") or "mode2"
    single = bool(getattr(args, "single", False))
    ranks = list(range(device_num)) if ranks is None else list(ranks)
    groups = _local_groups(ranks, pairs, mode, single=single)
    expected = sum(len(group) for group in groups)
    if not groups:
        rank_text = ",".join(str(rank) for rank in ranks)
        run_log.fail(f"错误: 选中卡 {rank_text} 没有可执行的本地卡对"
                     f"（device_num={device_num}）")
        return
    mode_text = f"{mode}({_GROUP_MODE_DESC.get(mode, mode)})"
    if single:
        mode_text += ", 单方向"
    if pairs is not None:
        run_log.info(f"本地模式: device_num={device_num}, -pair={expected} 个定向卡对, "
                     f"分组模式={mode_text}, 共 {len(groups)} 组")
    else:
        run_log.info(f"本地模式: device_num={device_num}, 分组模式={mode_text}, "
                     f"{len(groups)} 组, 预期用例数={expected}")
    for index, group in enumerate(groups, 1):
        group_text = (f"全部 {len(group)} 个卡对" if mode == "mode3"
                      else _group_text(group))
        run_log.info(f"组 {index}/{len(groups)}: {group_text} ({len(group)} 个并发)")

    run_log.info(SECTION_CASE_RUN)
    command = local_run_script(args, groups, run_log.path, case_timeout(args))
    run_log.detail(f"command : \n{command}")
    process = subprocess.Popen(
        command,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        encoding="utf-8",
        errors="replace",
        bufsize=1,
        shell=True,
        start_new_session=True,
    )
    completed_pairs = set()
    try:
        pass_count, success_count, fail_count = _stream_output(
            process, run_log, None, verbose=verbose, expected=expected,
            completed_pairs=completed_pairs)
    finally:
        terminate_process(process)

    all_pairs = [pair for group in groups for pair in group]
    missing = [pair for pair in all_pairs if pair not in completed_pairs]
    completed = success_count + fail_count
    for pair in missing[:ERROR_PREVIEW_LIMIT]:
        completed += 1
        run_log.fail(f"用例 {completed}/{expected}: {_pair_text(pair)}"
                     f" [无结果，判失败]")
    if len(missing) > ERROR_PREVIEW_LIMIT:
        run_log.fail(f"  ... 共 {len(missing)} 个卡对未产生结果")
    run_log.info(f"St pass 应该出现次数为: {expected} 实际出现次数: {pass_count}")
    failed_count = fail_count + len(missing)
    passed = success_count == expected and failed_count == 0
    run_log.info(SECTION_SUMMARY)
    outcome = f"test_success 次数: {success_count}, test_fail 次数: {fail_count}"
    if missing:
        outcome += f", 未产生结果: {len(missing)}, 失败合计: {failed_count}"
    if passed:
        run_log.ok(outcome)
    else:
        run_log.fail(outcome)
    run_log.write_json("svm_summary.json", {
        "mode": "local",
        "device_num": device_num,
        "ranks": ranks,
        "group_mode": mode,
        "single": single,
        "groups": len(groups),
        "expected": expected,
        "st_pass": pass_count,
        "test_success": success_count,
        "test_fail": fail_count,
        "missing": len(missing),
        "failed": failed_count,
        "pass": passed,
    })
