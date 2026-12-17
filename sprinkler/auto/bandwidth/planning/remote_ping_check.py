"""Remote ping-check planning and execution without agents on targets."""

from contextlib import closing

from sprinkler.auto.bandwidth.common import mode_list
from sprinkler.auto.bandwidth.planning.eid_pairs import host_device_eid_pairs
from sprinkler.auto.bandwidth.planning.ping_check import PingCheckRunner
from sprinkler.auto.bandwidth.topology.inventory import (
    ClusterInventoryCollector,
    local_xboard_pairs_from_inventory,
)
from sprinkler.base.ranges import parse_range
from sprinkler.connect.base import ResultProcessor
from sprinkler.connect.ssh import SSHOSConnector
from sprinkler.connect.targets import TargetContext

_PING_MODES = ("h2d", "d2h", "d2d")


def resolve_ping_modes(mode, ranks):
    """Resolve effective modes; None/empty means the user omitted -mode."""
    if not ranks:
        raise ValueError("rank cannot be empty")
    text = str(mode or "").strip()
    if not text:
        return ["h2d", "d2h"] if len(ranks) == 1 else ["h2d", "d2h", "d2d"]
    modes = mode_list(text)
    unsupported = [item for item in modes if item not in _PING_MODES]
    if unsupported:
        raise ValueError("ping-check only supports h2d/d2h/d2d: " + ",".join(unsupported))
    if len(ranks) == 1 and any(item not in {"h2d", "d2h"} for item in modes):
        raise ValueError("single-rank ping-check only supports h2d or d2h")
    return modes


def _host_pairs_by_rank(topology, host_device_pairs):
    pairs = {}
    for rank, entry in topology.entries.items():
        values = host_device_pairs.get(entry.device_id)
        if values is None:
            values = host_device_pairs.get(rank)
        if values:
            pairs[rank] = values
    return pairs


def build_remote_ping_pairs(topology, host_device_pairs, inventory, target, ranks, modes,
                            *, d2d_mode="many-to-one", d2d_main=None):
    available = sorted(topology.entries)
    missing = [rank for rank in ranks if rank not in topology.entries]
    if missing:
        available_text = ",".join(str(rank) for rank in available) or "none"
        raise ValueError(
            f"rank {missing} not available on {target.label()}; available ranks: {available_text}")

    by_rank = _host_pairs_by_rank(topology, host_device_pairs)
    if any(mode in {"h2d", "d2h"} for mode in modes):
        missing_eid = [rank for rank in ranks if rank not in by_rank]
        if missing_eid:
            raise ValueError(
                f"host/device EID missing on {target.label()} for ranks {missing_eid}")

    pairs = []
    for mode in modes:
        if mode in {"h2d", "d2h"}:
            pairs.extend(host_device_eid_pairs(mode, ranks, by_rank))
        else:
            pairs.extend(local_xboard_pairs_from_inventory(
                topology, inventory, ranks, link_mode="all",
                d2d_mode=d2d_mode, master_rank=d2d_main))
    for pair in pairs:
        pair["execution_host"] = target.host
    return pairs


def collect_remote_ping_pairs(args, targets, ranks, modes):
    manager = SSHOSConnector(args=args, result_processor=ResultProcessor())
    collector = ClusterInventoryCollector(args, manager)
    pairs = []
    for target in targets:
        with closing(manager.connect_client(target)) as client:
            topology, host_device_pairs, inventory = collector.collect_host_with_client(
                client, target, local_fallback=False)
        pairs.extend(build_remote_ping_pairs(
            topology, host_device_pairs, inventory, target, ranks, modes,
            d2d_mode=getattr(args, "d2d_mode", "many-to-one"),
            d2d_main=getattr(args, "d2d_main", None)))
    return pairs


def run_remote_ping_check(args, run_log=None, on_result=None, mode=None):
    ranks = parse_range(str(getattr(args, "rank", "") or ""))
    if not ranks:
        raise ValueError("rank cannot be empty")
    modes = resolve_ping_modes(mode, ranks)
    targets = TargetContext(args).get_targets("cpu_os")
    if not targets:
        raise ValueError("ping-check requires remote CPU OS target(s)")

    pairs = collect_remote_ping_pairs(args, targets, ranks, modes)
    if run_log is not None:
        run_log.info(f"rank={','.join(str(rank) for rank in ranks)} modes={','.join(modes)} "
                     f"pair_total={len(pairs)}")
    results = PingCheckRunner(args=args, run_log=run_log, targets=targets).run(
        pairs, on_result=on_result)
    return {"ranks": ranks, "modes": modes, "pairs": pairs, "targets": targets,
            "results": results}
