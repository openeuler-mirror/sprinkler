"""Remote ping-check planning and execution without agents on targets."""

from types import SimpleNamespace

from sprinkler.auto.bandwidth.common import mode_list
from sprinkler.auto.bandwidth.planning.eid_pairs import (
    EidPairPlanContext,
    PAIR_REQUEST_OPTIONS,
    PairPlanSnapshot,
    collect_target_snapshot,
    partition_executable_pairs,
)
from sprinkler.auto.bandwidth.planning.ping_check import PingCheckRunner
from sprinkler.base.ranges import parse_range
from sprinkler.concurrency import run_parallel
from sprinkler.execution import RunResult, create_request_runner, register_feature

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
                            *, d2d_mode="many-to-one", d2d_main=None, options=None):
    available = (sorted(topology.entries) if topology is not None else
                 sorted({int(item["rank"]) for item in inventory.get("ranks") or []}
                        | {int(rank) for rank in host_device_pairs}))
    missing = [rank for rank in ranks if rank not in available]
    if missing:
        available_text = ",".join(str(rank) for rank in available) or "none"
        raise ValueError(
            f"rank {missing} not available on {target.label()}; available ranks: {available_text}")
    if topology is None and "d2d" in modes:
        raise ValueError(f"rootinfo topology missing on {target.label()}")

    by_rank = (_host_pairs_by_rank(topology, host_device_pairs)
               if topology is not None else dict(host_device_pairs))
    if any(mode in {"h2d", "d2h"} for mode in modes):
        missing_eid = [rank for rank in ranks if rank not in by_rank]
        if missing_eid:
            raise ValueError(
                f"host/device EID missing on {target.label()} for ranks {missing_eid}")

    plan_options = dict(options or {})
    plan_options["rank"] = ",".join(str(rank) for rank in ranks)
    plan_options["mode"] = ",".join(modes)
    if not plan_options.get("d2d_mode"):
        plan_options["d2d_mode"] = d2d_mode
    if plan_options.get("d2d_main") is None:
        plan_options["d2d_main"] = d2d_main
    snapshot = PairPlanSnapshot(
        topology=topology, host_device_pairs=by_rank, inventory=inventory, target=target)
    _, _, pairs = EidPairPlanContext.from_snapshot(snapshot, plan_options).plan()
    for pair in pairs:
        pair["execution_host"] = target.host
    return pairs


def _pair_plan_options(args, ranks, modes):
    """Copy every exposed pair option so remote planning matches local planning."""
    options = {name: getattr(args, name) for name in PAIR_REQUEST_OPTIONS
               if hasattr(args, name)}
    options["rank"] = ",".join(str(rank) for rank in ranks)
    options["mode"] = ",".join(modes)
    return options


def collect_remote_ping_pairs(args, targets, ranks, modes):
    pairs = []
    options = _pair_plan_options(args, ranks, modes)
    for target in targets:
        snapshot = collect_target_snapshot(target, args)
        pairs.extend(build_remote_ping_pairs(
            snapshot.topology, snapshot.host_device_pairs, snapshot.inventory, target, ranks, modes,
            options=options))
    return pairs


def _settings_from_request(request, options):
    settings = SimpleNamespace(**dict(options))
    settings.parallel = request.parallel
    settings.timeout = request.timeout
    settings.connect_timeout = request.connect_timeout
    return settings


@register_feature(
    "ping_check", target_type="cpu_os", supports_local=True,
    option_names=PAIR_REQUEST_OPTIONS, connection_type="ssh_os")
def run_ping_check_request(request, run_log=None):
    options = dict(request.options)
    options["rank"] = str(options.get("rank") or "0-7")
    options.setdefault("d2d_mode", "many-to-one")
    try:
        ranks = parse_range(options["rank"])
        modes = resolve_ping_modes(options.get("mode"), ranks)
        options["mode"] = ",".join(modes)
        settings = _settings_from_request(request, options)
        targets = list(request.targets)
        def plan_one(target):
            try:
                return target, collect_remote_ping_pairs(
                    settings, [target], ranks, modes), ""
            except Exception as exc:
                return target, [], str(exc)

        planned = run_parallel(
            targets, plan_one, workers=request.parallel, label="ping-plan")
        pairs = [pair for _, target_pairs, _ in planned for pair in target_pairs]
        pairs, skipped = partition_executable_pairs(pairs)
        if run_log is not None:
            run_log.info(
                f"rank={','.join(str(rank) for rank in ranks)} "
                f"modes={','.join(modes)} pair_total={len(pairs)} "
                f"skipped_no_topo_mapping={skipped}")
        runner = PingCheckRunner(
            args=settings, run_log=run_log, targets=targets,
            ssh_runner=create_request_runner(request, run_log))
        results = runner.run(pairs)
    except Exception as exc:
        return RunResult(feature=request.feature, ok=False, errors=[str(exc)])
    errors = [
        str(result.get("reason") or result.get("error_type") or "ping failed")
        for result in results if not result.get("ok")
    ]
    data = {"ranks": ranks, "modes": modes, "pairs": pairs}
    by_host = {}
    for result in results:
        by_host.setdefault(str(result.get("host") or ""), []).append(result)
    target_results = []
    for target, _target_pairs, plan_error in planned:
        target_hits = by_host.get(target.host, [])
        target_errors = [plan_error] if plan_error else []
        if not plan_error and not target_hits:
            target_errors.append("no ping results for target")
        passed = sum(1 for result in target_hits if result.get("ok"))
        ok = not target_errors and bool(target_hits) and passed == len(target_hits)
        if not ok and not target_errors:
            target_errors.append(f"{passed}/{len(target_hits)} ping results passed")
        target_results.append({
            "target": target.label(), "host": target.host, "port": target.port,
            "ok": ok, "passed": passed, "total": len(target_hits),
            "errors": target_errors,
        })
        errors.extend(f"{target.host}: {error}" for error in target_errors)
    data["target_results"] = target_results
    ok = bool(target_results) and all(item["ok"] for item in target_results)
    return RunResult(
        feature=request.feature, ok=ok, data=data,
        targets=list(results), errors=errors,
    )
