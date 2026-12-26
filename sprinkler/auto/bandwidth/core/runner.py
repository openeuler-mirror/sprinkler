"""Run URMA bandwidth checks from planned EID pairs."""

from dataclasses import replace
from types import SimpleNamespace

from sprinkler.auto.bandwidth.report import BandwidthReport
from sprinkler.auto.bandwidth.common import mode_list, xboard_link_mode, udie_link_mode, XBOARD_MODES, UBOE_MODES, UBOE_XBOARD_MODE, INTRA_MODES, unique_ints, tag_results, parse_pair_spec
from sprinkler.auto.bandwidth.planning.eid_pairs import (
    EidPairPlanContext,
    collect_target_snapshot,
    partition_executable_pairs,
    plan_eid_pairs,
    pair_ranks as plan_pair_ranks,
)
from sprinkler.auto.bandwidth.planning.ping_check import PingCheckRunner, PingPrecheck
from sprinkler.auto.bandwidth.urma.results import UrmaBandwidthResultView
from sprinkler.auto.bandwidth.urma.planner import UrmaTrafficRunner, log_summary_traffic_plan
from sprinkler.auto.health.config_hugepage import ensure_hugepages, hugepages_configured
from sprinkler.base.log import RunLog
from sprinkler.base.ranges import parse_range
from sprinkler.cli_adapter import option_passed, request_from_args
from sprinkler.concurrency import run_parallel
from sprinkler.execution import RunResult, create_request_runner, register_feature, run_feature

CHECK_ID = "urma_bandwidth"

URMA_REQUEST_DEFAULTS = {
    "mode": "all", "rank": "0-7", "pair_spec": "", "xboard_pair_spec": "",
    "same_plane": False, "d2d_mode": "many-to-one",
    "d2d_main": None, "server_rank": None, "remote_plan": "", "local": "",
    "urma_mode": "write_bw", "urma_opts": None, "duration": 30,
    "port_offset": 0, "port_base": 52000, "numactl_m": "", "single": False,
    "machine_type": None, "macros": "0-7", "bond_ip_map": "",
    "uboe_port": 62600, "uboe_opts": None, "target": None, "udie": None,
}


def _urma_settings(request):
    values = dict(URMA_REQUEST_DEFAULTS)
    values.update(request.options)
    values["_mode_explicit"] = "mode" in request.options
    if values.get("machine_type") and not values["_mode_explicit"]:
        from sprinkler.auto.bandwidth.urma.physical_port import default_mode_for_machine
        mode = default_mode_for_machine(values["machine_type"])
        if mode:
            values["mode"] = mode
    values["timeout"] = request.timeout
    values["connect_timeout"] = request.connect_timeout
    values["parallel"] = request.parallel
    values["_rank_explicit"] = "rank" in request.options
    values["_macros_explicit"] = "macros" in request.options
    values["_udie_explicit"] = "udie" in request.options
    values["_request"] = request
    return SimpleNamespace(**values)


def _rank_was_explicit(args):
    value = getattr(args, "_rank_explicit", None)
    if value is not None:
        return bool(value)
    from sprinkler.utils.utils import argv_has_flag
    return argv_has_flag("-rank")


def _plan_phase(args, run_log, **overrides):
    values = dict(vars(args))
    values.update(overrides)
    snapshot = getattr(args, "_snapshot", None)
    if snapshot is not None:
        return EidPairPlanContext.from_snapshot(
            snapshot, values, run_log=run_log).plan()
    request = getattr(args, "_request", None)
    if request is not None:
        return EidPairPlanContext.from_request(
            request, run_log, options=values).plan()
    return plan_eid_pairs(SimpleNamespace(**values), run_log)


def _ping_precheck(args, run_log, pairs):
    request = getattr(args, "_request", None)
    if request is None:
        return PingPrecheck(args, run_log, PingCheckRunner).run(pairs)
    return PingPrecheck(
        args, run_log, PingCheckRunner,
        targets=request.targets,
        ssh_runner=create_request_runner(request, run_log),
    ).run(pairs)


class UrmaBandwidthRequest:
    def __init__(self, args):
        self.args = args
        self.values = [str(value).strip() for value in (getattr(args, "urma_bandwidth", None) or [])
                       if str(value).strip()]
        self.mode_text = str(getattr(args, "mode", "") or "").lower()
        self.rank = ""
        self.master_rank = ""
        self.server_rank = str(getattr(args, "server_rank", "") or "").strip()
        self.modes = []
        self.positional_mode = False

    def _mode_is_explicit(self):
        explicit = getattr(self.args, "_mode_explicit", None)
        if explicit is not None:
            return bool(explicit) or self.positional_mode
        return self.positional_mode or self.mode_text.strip().lower() not in ("", "all")

    def apply(self):
        self.parse_positionals()
        machine_type = getattr(self.args, "machine_type", None)
        if machine_type and not self._mode_is_explicit():
            from sprinkler.auto.bandwidth.urma.physical_port import default_mode_for_machine
            mode = default_mode_for_machine(machine_type)
            if mode:
                self.mode_text = mode
                setattr(self.args, "mode", mode)
        self.modes = mode_list(self.mode_text)
        xboard_link_mode(self.modes, udie_link_mode(getattr(self.args, "udie", None)))
        arg_rank = str(getattr(self.args, "rank", "") or "").strip()
        # xd2d/ubg 不设默认 rank（跨板模式按拓扑自动发现），
        # 但必须保留用户显式传入的 -rank（如 -rank 0-7 要打7张卡而非全部）。
        # 由于 argparse 默认值也是 "0-7"，无法通过值本身区分"用户传了"和"默认值"，
        # 改用扫描 sys.argv 的方式判断。
        if self.modes[0] in {*XBOARD_MODES, UBOE_XBOARD_MODE} and not self.rank:
            if not _rank_was_explicit(self.args):
                arg_rank = ""
        self.rank = self.rank or arg_rank or ("" if self.modes[0] in {*XBOARD_MODES, UBOE_XBOARD_MODE} else "0-7")
        if any(mode not in {*INTRA_MODES, *XBOARD_MODES, *UBOE_MODES} for mode in self.modes):
            raise ValueError(f"bad -urma-bandwidth mode: {self.mode_text}; "
                             f"expected h2d/d2h/d2d/xd2d/ubg/uboe/uboe-xboard/all or comma combinations")
        if self.server_rank and self.modes[0] not in {*XBOARD_MODES, UBOE_XBOARD_MODE}:
            raise ValueError("-server-rank is only supported by xd2d/ubg/uboe-xboard bandwidth mode")
        if self.server_rank:
            parse_range(self.server_rank)
        if self.master_rank and not str(self.master_rank).isdecimal():
            raise ValueError(f"bad d2d main rank: {self.master_rank}")
        self.set_arg("rank", self.rank, "-rank")
        if self.master_rank:
            self.set_arg("d2d_main", int(self.master_rank), "-d2d-main")
        setattr(self.args, "bandwidth_modes", self.modes)
        return self.modes

    def parse_positionals(self):
        if len(self.values) > 3:
            raise ValueError(f"too many positional args for -urma-bandwidth: {self.values}")
        if not self.values:
            return
        first = self.values[0].lower()
        first_parts = [part.strip() for part in first.split(",") if part.strip()]
        if first_parts and all(part in {"h2d", "d2h", "d2d", "xd2d", "ubg", "uboe", "uboe-xboard", "all"}
                               for part in first_parts):
            self.mode_text = first
            self.positional_mode = True
            self.rank = self.values[1] if len(self.values) >= 2 else ""
            self.master_rank = self.values[2] if len(self.values) >= 3 else ""
        else:
            self.rank = self.values[0]
            self.master_rank = self.values[1] if len(self.values) >= 2 else ""

    def set_arg(self, name, value, label):
        current = getattr(self.args, name, None)
        if name == "rank" and current == "0-7":
            if not _rank_was_explicit(self.args):
                current = ""
        if current not in ("", None) and current != value:
            raise ValueError(f"{label} conflicts with -urma-bandwidth positional value: {value}")
        setattr(self.args, name, value)

def ping_rank_spec(args):
    """h2d 预检的 rank 范围。

    仅 d2d 模式且指定 -pair 时，只 ping 参与打流的卡；
    显式 -rank（命令行参数或 -urma-bandwidth 位置参数）优先；
    混合模式（如 -mode all / h2d,d2d）保持完整 -rank 范围，
    因为 h2d/d2h 阶段也要用它选卡。
    """
    rank_spec = str(getattr(args, "rank", "") or "")
    pair_spec = str(getattr(args, "pair_spec", "") or "").strip()
    if not pair_spec or list(getattr(args, "bandwidth_modes", None) or []) != ["d2d"]:
        return rank_spec
    if _rank_was_explicit(args) or rank_spec not in ("", "0-7"):
        return rank_spec
    ranks = unique_ints(rank for pair in parse_pair_spec(pair_spec) for rank in pair)
    return ",".join(str(rank) for rank in ranks)

def run_urma_bandwidth(args, run_log):
    if not getattr(args, "bandwidth_modes", None):
        UrmaBandwidthRequest(args).apply()
    if getattr(args, "bandwidth_modes", [None])[0] in UBOE_MODES:
        # UBOE is a separate backend (device-side ethernet parameter plane); it bypasses
        # the intra h2d ping pre-check and planning entirely. Cross-board mirrors the
        # local backend but sources peer cards over -ip.
        from sprinkler.auto.bandwidth.uboe.planner import (
            run_uboe_bandwidth, run_uboe_xboard_bandwidth)
        if getattr(args, "bandwidth_modes", [None])[0] == UBOE_XBOARD_MODE:
            request = getattr(args, "_request", None)
            return run_uboe_xboard_bandwidth(
                args, run_log, targets=getattr(request, "targets", None))
        return run_uboe_bandwidth(args, run_log)
    has_machine_type = getattr(args, "machine_type", None) is not None
    if has_machine_type:
        from sprinkler.auto.bandwidth.urma.physical_port import validate_phy_port_args
        validate_phy_port_args(args)
        return run_physical_port_bandwidth(args, run_log)
    has_intra_pair = bool(getattr(args, "pair_spec", ""))
    has_xboard_pair = bool(getattr(args, "xboard_pair_spec", ""))
    if has_intra_pair and has_xboard_pair:
        return run_mixed_bandwidth(args, run_log)
    mode_values = getattr(args, "bandwidth_modes", [None])
    if (mode_values[0] in XBOARD_MODES
            or (mode_values == ["d2d"] and has_xboard_pair)):
        return run_local_xboard_bandwidth(args, run_log)
    ping_args = SimpleNamespace(**{**vars(args), "mode": "h2d"})
    ping_args.rank = ping_rank_spec(args)
    _, ranks, pairs = _plan_phase(ping_args, run_log)
    run_log.info(f"ping_phase=h2d rank={','.join(str(rank) for rank in ranks)} pair_total={len(pairs)}")
    passed_pairs, ping_failed = _ping_precheck(ping_args, run_log, pairs)
    tag_results(ping_failed, execution_status="ping_failed", bandwidth_phase="h2d", ping=False)
    passed_ranks = {rank for pair in passed_pairs for rank in plan_pair_ranks(pair) if rank is not None}
    passed_targets = {pair.get("target") for pair in passed_pairs if pair.get("target")}
    if "d2d" in getattr(args, "bandwidth_modes", []) and getattr(args, "pair_spec", ""):
        for client_rank, server_rank in parse_pair_spec(getattr(args, "pair_spec", "")):
            passed_ranks.add(client_rank)
            passed_ranks.add(server_rank)
    results = list(ping_failed)
    for mode in getattr(args, "bandwidth_modes", None):
        results.extend(run_urma_bandwidth_mode(args, run_log, mode, passed_ranks, passed_targets))
    return results

def _prepare_intra_phase(args, run_log):
    intra_args = SimpleNamespace(**{**vars(args), "mode": "d2d"})
    _, _, intra_pairs = _plan_phase(intra_args, run_log)
    intra_pairs = [p for p in intra_pairs if p.get("ok", True)]
    run_log.info(f"mixed_intra_phase=d2d pair_spec={getattr(args, 'pair_spec', '')} pair_total={len(intra_pairs)}")
    return intra_pairs, intra_args


def _prepare_xboard_phase(args, run_log, xboard_mode):
    values = dict(vars(args))
    values["mode"] = xboard_mode
    values["pair_spec"] = ""
    xboard_args = SimpleNamespace(**values)
    _, _, xboard_pairs = _plan_phase(xboard_args, run_log)
    total_planned = len(xboard_pairs)
    xboard_pairs, skipped = partition_executable_pairs(xboard_pairs)
    xboard_pairs = [p for p in xboard_pairs if p.get("ok", True)]
    run_log.info(f"mixed_xboard_phase={xboard_mode} xboard_pair_spec={getattr(args, 'xboard_pair_spec', '')} "
                 f"pair_total={len(xboard_pairs)} planned={total_planned} skipped_no_topo_mapping={skipped}")
    traffic_pairs, ping_failed = _ping_precheck(xboard_args, run_log, xboard_pairs)
    run_log.log("WARN" if ping_failed else "INFO",
                f"mixed_xboard_{xboard_mode} ping_check={'failed' if ping_failed else 'passed'} total={len(traffic_pairs)}")
    return traffic_pairs, xboard_args


def _plan_pairs(pairs, args, run_log):
    if not pairs:
        return []
    runner = UrmaTrafficRunner(args=args, run_log=run_log)
    return runner.plan(pairs)


def _execute_pairs(resolved, args, run_log):
    if not resolved:
        return []
    runner = UrmaTrafficRunner(args=args, run_log=run_log)
    traffic_results = runner.execute(resolved, silent=True)
    return traffic_results


def _xboard_mode_from(original_mode):
    if original_mode in XBOARD_MODES:
        return original_mode
    return "d2d" if original_mode == "d2d" else "xd2d"


def run_mixed_bandwidth(args, run_log):
    results = []
    original_mode = getattr(args, "bandwidth_modes", ["xd2d"])[0]
    has_intra = bool(getattr(args, "pair_spec", ""))
    has_xboard = bool(getattr(args, "xboard_pair_spec", ""))

    if has_intra and has_xboard:
        xboard_mode = _xboard_mode_from(original_mode)
        intra_pairs, intra_args = _prepare_intra_phase(args, run_log)
        xboard_pairs, xboard_args = _prepare_xboard_phase(args, run_log, xboard_mode)
        run_log.info("traffic_plan phase=2")
        phases = []
        intra_resolved = []
        if intra_pairs:
            intra_runner = UrmaTrafficRunner(args=intra_args, run_log=run_log)
            intra_resolved = intra_runner.plan(intra_pairs, log_plan=False)
            phases.append(("intra_d2d", intra_runner.command_builder, intra_runner.link_mode, intra_resolved))
        xboard_resolved = []
        if xboard_pairs:
            xboard_runner = UrmaTrafficRunner(args=xboard_args, run_log=run_log)
            xboard_resolved = xboard_runner.plan(xboard_pairs, log_plan=False)
            phases.append((xboard_mode, xboard_runner.command_builder, xboard_runner.link_mode, xboard_resolved))
        log_summary_traffic_plan(run_log, phases)
        run_log.info("traffic_start parallel phase=2")
        phase_jobs = []
        if intra_resolved:
            phase_jobs.append(("mixed_intra_d2d", intra_resolved, intra_args))
        if xboard_resolved:
            phase_jobs.append((f"mixed_xboard_{xboard_mode}", xboard_resolved, xboard_args))

        def run_phase(job):
            phase, resolved, phase_args = job
            return phase, _execute_pairs(resolved, phase_args, run_log)

        for phase, traffic_results in run_parallel(
                phase_jobs, run_phase, workers=2, label="urma-mixed"):
            results.extend(tag_results(traffic_results, bandwidth_phase=phase, ping=True))
    else:
        if has_intra:
            intra_pairs, intra_args = _prepare_intra_phase(args, run_log)
            if intra_pairs:
                intra_resolved = _plan_pairs(intra_pairs, intra_args, run_log)
                traffic_results = _execute_pairs(intra_resolved, intra_args, run_log)
                results.extend(tag_results(traffic_results, bandwidth_phase="mixed_intra_d2d", ping=True))
        if has_xboard:
            xboard_mode = _xboard_mode_from(original_mode)
            xboard_pairs, xboard_args = _prepare_xboard_phase(args, run_log, xboard_mode)
            if xboard_pairs:
                xboard_resolved = _plan_pairs(xboard_pairs, xboard_args, run_log)
                traffic_results = _execute_pairs(xboard_resolved, xboard_args, run_log)
                results.extend(tag_results(traffic_results, bandwidth_phase=f"mixed_xboard_{xboard_mode}", ping=True))
    return results

def run_local_xboard_bandwidth(args, run_log):
    mode = getattr(args, "bandwidth_modes", ["xd2d"])[0]
    phase_args = SimpleNamespace(**{**vars(args), "mode": mode})
    _, ranks, pairs = _plan_phase(phase_args, run_log)
    tag_results(pairs, pair_source="local_xboard_inventory")
    pairs, skipped = partition_executable_pairs(pairs)
    run_log.info(f"phase={mode} rank={','.join(str(rank) for rank in ranks)} pair_total={len(pairs)} "
                 f"skipped_no_topo_mapping={skipped}")
    traffic_pairs, ping_failed = _ping_precheck(phase_args, run_log, pairs)
    results = tag_results(ping_failed, execution_status="ping_failed", bandwidth_phase=mode, ping=False)
    traffic_results = UrmaTrafficRunner(args=phase_args, run_log=run_log).run(traffic_pairs) if traffic_pairs else []
    results += tag_results(traffic_results, bandwidth_phase=mode, ping=True)
    return results

def run_physical_port_bandwidth(args, run_log):
    """Per-physical-port bandwidth testing entry point.

    Discovers ports from rootinfo (or user input), builds base pairs, then
    runs each ``(udie, macro, batch)`` combination sequentially to avoid
    contention between ports on the same NPU pair.
    """
    from sprinkler.auto.bandwidth.urma.physical_port import (
        resolve_physical_port_pairs, auto_discover_pairs,
        macros_to_port_specs, phy_port_bw_threshold,
        partition_non_conflicting, discover_port_specs)
    from sprinkler.auto.bandwidth.urma.executor import UrmaCommandExecutor
    from sprinkler.auto.bandwidth.urma.show_resolver import UrmaShowResolver

    mode = getattr(args, "bandwidth_modes", ["xd2d"])[0]
    phase_args = SimpleNamespace(**{**vars(args), "mode": mode})

    pair_spec = str(getattr(args, "pair_spec", "") or "").strip()
    snapshot = getattr(args, "_snapshot", None)
    base_pairs = auto_discover_pairs(
        host_device_pairs=snapshot.host_device_pairs if snapshot is not None else None,
        pair_spec=pair_spec or None)
    if snapshot is not None:
        for pair in base_pairs:
            pair["execution_host"] = snapshot.target.host
    ranks = sorted({p.get("client_rank") for p in base_pairs}
                   | {p.get("server_rank") for p in base_pairs})

    machine_type = getattr(args, "machine_type", None)
    port_groups = discover_port_specs(
        args, run_log=run_log,
        topology=snapshot.topology if snapshot is not None else None)

    # Separate ok=False pairs (e.g. missing EID) so they appear once, not N times
    failed_pairs = [p for p in base_pairs if not p.get("ok", True)]
    ok_pairs = [p for p in base_pairs if p.get("ok", True)]
    if failed_pairs:
        run_log.log("WARN",
            f"phy_port: {len(failed_pairs)} base pair(s) with ok=False "
            f"(will report once, not per port)")
    batches = partition_non_conflicting(ok_pairs)

    total_specs = sum(len(macros_to_port_specs(udie, macros, machine_type))
                      for udie, macros in port_groups)
    total_rounds = total_specs * len(batches)

    run_log.info(f"phy_port phase={mode} base_pairs={len(base_pairs)} "
                 f"ok={len(ok_pairs)} failed={len(failed_pairs)} "
                 f"ranks={ranks} auto_pair={not bool(pair_spec)} "
                 f"udies={len(port_groups)} batches={len(batches)} "
                 f"total_rounds={total_rounds}")
    for udie, macros in port_groups:
        run_log.info(f"phy_port udie={udie} macros={macros}")

    if not ok_pairs:
        run_log.info("phy_port: no executable base pairs")
        return list(failed_pairs)

    executor = UrmaCommandExecutor(args=phase_args)
    resolver = UrmaShowResolver(executor)
    threshold = phy_port_bw_threshold(args)
    run_log.info(f"phy_port bw_threshold={f'{threshold:.0f}' if threshold else 'none'}")
    runner = UrmaTrafficRunner(args=phase_args, run_log=run_log, show_resolver=resolver,
                               bw_threshold=threshold)

    round_num = 0
    all_results = list(failed_pairs)
    for udie, macros in port_groups:
        specs = macros_to_port_specs(udie, macros, machine_type)
        for spec in specs:
            for batch_idx, batch in enumerate(batches):
                round_num += 1
                round_pairs = resolve_physical_port_pairs(
                    batch, resolver, args, target_specs=[spec])
                batch_ranks = sorted({p.get("client_rank") for p in batch}
                                     | {p.get("server_rank") for p in batch})
                run_log.info(
                    f"######## phy_port round={round_num}/{total_rounds} "
                    f"udie={udie} macro={spec[2]} port=0x{spec[1]:04x} "
                    f"batch={batch_idx + 1}/{len(batches)} "
                    f"ranks={batch_ranks} pairs={len(round_pairs)} ########")
                round_results = runner.run(round_pairs) if round_pairs else []
                all_results.extend(round_results)

    tag_results(all_results, bandwidth_phase=mode, pair_source="physical_port")
    return all_results


def check_cpu_hugepages(run_log):
    if hugepages_configured():
        return
    run_log.info("检测到未配置大页，自动进行配置")
    ensure_hugepages(run_log)

def run_urma_bandwidth_mode(args, run_log, mode, passed_ranks, passed_targets):
    if mode in {"h2d", "d2h"} and getattr(args, "_snapshot", None) is None:
        check_cpu_hugepages(run_log)
    phase_args = SimpleNamespace(**{**vars(args), "mode": mode})
    _, ranks, pairs = _plan_phase(phase_args, run_log)
    pairs, skipped = partition_executable_pairs(pairs)
    pairs = [pair for pair in pairs if pair_ping_passed(pair, passed_ranks, passed_targets)]
    run_log.info(f"phase={mode} rank={','.join(str(rank) for rank in ranks)} pair_total={len(pairs)} "
                 f"skipped_no_topo_mapping={skipped}")
    traffic_results = UrmaTrafficRunner(args=phase_args, run_log=run_log).run(pairs) if pairs else []
    tag_results(traffic_results, bandwidth_phase=mode, ping=True)
    return traffic_results

def pair_ping_passed(pair, passed_ranks, passed_targets):
    ranks = unique_ints((pair.get("client_rank"), pair.get("server_rank")))
    target = pair.get("target")
    return all(rank in passed_ranks for rank in ranks) if ranks else not target or target in passed_targets


URMA_REQUEST_OPTIONS = (
    "urma_bandwidth", "pair_spec", "xboard_pair_spec", "mode", "d2d_main",
    "d2d_mode", "same_plane", "urma_mode", "urma_opts", "duration",
    "port_offset", "port_base", "numactl_m", "server_rank", "bond_ip_map",
    "uboe_port", "uboe_opts", "machine_type", "macros", "single", "rank",
    "remote_plan", "local", "target", "udie",
)


def _request_from_args(args, feature):
    options = {}
    for name in URMA_REQUEST_OPTIONS:
        if name == "urma_bandwidth":
            if feature == "urma_bandwidth":
                options[name] = list(getattr(args, name, None) or [])
            continue
        if not hasattr(args, name):
            continue
        value = getattr(args, name)
        if (name in ("mode", "rank", "macros", "udie")
                and value == URMA_REQUEST_DEFAULTS[name]
                and not option_passed(f"-{name}")):
            continue
        options[name] = value
    return request_from_args(args, feature, options=options)


def _run_remote_control_bandwidth(request, settings, run_log):
    def run_one(target):
        target_errors = []
        results = []
        try:
            snapshot = collect_target_snapshot(target, settings)
            target_request = replace(request, targets=(target,))
            target_settings = SimpleNamespace(**vars(settings))
            target_settings._snapshot = snapshot
            target_settings._request = target_request
            if target.is_local and any(mode in {"h2d", "d2h"}
                                       for mode in getattr(settings, "bandwidth_modes", [])):
                check_cpu_hugepages(run_log)
            results = run_urma_bandwidth(target_settings, run_log) or []
        except Exception as exc:
            target_errors.append(str(exc))
        passed = sum(1 for result in results if run_log.formatter.result_ok(result))
        total = len(results)
        ok = bool(results) and passed == total and not target_errors
        if not ok and not target_errors:
            target_errors.append(f"{passed}/{total} results passed")
        summary = {
            "target": target.label(), "host": target.host, "port": target.port,
            "user": target.user, "ok": ok, "passed": passed, "total": total,
            "errors": list(target_errors),
        }
        return summary, results, target_errors

    targets = list(request.targets)
    outcomes = run_parallel(
        targets, run_one, workers=getattr(settings, "parallel", None), label="urma-bandwidth")
    target_results = [summary for summary, _, _ in outcomes]
    all_results = [result for _, results, _ in outcomes for result in results]
    errors = [f"{summary['host']}: {error}"
              for summary, _, target_errors in outcomes for error in target_errors]
    ok = bool(target_results) and all(item["ok"] for item in target_results)
    return RunResult(
        feature=request.feature, ok=ok, targets=all_results,
        data={"target_results": target_results, "rc": 0 if ok else 1},
        errors=errors,
    )


@register_feature(
    "urma_bandwidth", target_type="cpu_os", supports_local=True,
    option_names=URMA_REQUEST_OPTIONS, connection_type="ssh_os")
def urma_bandwidth_request(request, run_log=None):
    args = _urma_settings(request)
    if run_log is None:
        run_log = RunLog(args, default_check_id=CHECK_ID)
    try:
        UrmaBandwidthRequest(args).apply()
        if UBOE_XBOARD_MODE in args.bandwidth_modes:
            return RunResult(
                feature=request.feature, ok=False,
                errors=["-mode uboe-xboard 已迁移到 -cluster-bw，当前暂不支持"])
        return _run_remote_control_bandwidth(request, args, run_log)
    except Exception as exc:
        return RunResult(feature=request.feature, ok=False, errors=[str(exc)])


def urma_bandwidth_execute(args):
    from sprinkler.auto.bandwidth.urma.results import bw_display_unit_for_args

    run_log = RunLog(args, default_check_id=CHECK_ID)
    run_log.info(f"log_dir={run_log.path}")
    try:
        request = _request_from_args(args, "urma_bandwidth")
        result = run_feature(request, run_log=run_log)
    except Exception as exc:
        return run_log.fail_error(CHECK_ID, exc)
    if not result.targets and result.errors:
        return run_log.fail_error(CHECK_ID, RuntimeError("; ".join(result.errors)))
    for error in result.errors:
        run_log.fail(str(error))

    bw_unit = bw_display_unit_for_args(_urma_settings(request))
    rc = run_log.finish_results(
        CHECK_ID, result.targets, UrmaBandwidthResultView(run_log.formatter, bw_unit=bw_unit),
        BandwidthReport(result.targets, unit=bw_unit))
    return 0 if result.ok and rc == 0 else 1
