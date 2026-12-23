"""URMA command preview action."""

from dataclasses import replace
from types import SimpleNamespace

from sprinkler.auto.bandwidth.core.runner import (
    URMA_REQUEST_OPTIONS,
    URMA_REQUEST_DEFAULTS as URMA_CMD_DEFAULTS,
    _urma_settings as _command_settings,
    _request_from_args,
)
from sprinkler.auto.bandwidth.planning.eid_pairs import (
    EidPairPlanContext,
    collect_target_snapshot,
    plan_eid_pairs,
)
from sprinkler.auto.bandwidth.urma.show_resolver import UrmaShowResolver
from sprinkler.auto.bandwidth.urma.executor import UrmaCommandExecutor
from sprinkler.auto.bandwidth.urma.commands import UrmaCommandBuilder
from sprinkler.auto.bandwidth.common import display_reason, pair_side_text, execution_host, args_mode_list, unique_ints, XBOARD_MODES, UBOE_MODES, UBOE_XBOARD_MODE
from sprinkler.base.log import RunLog
from sprinkler.concurrency import run_parallel
from sprinkler.execution import RunResult, register_feature, run_feature

CHECK_ID = "urma_cmd"

class UrmaCommandAction:
    def __init__(self, args, run_log, request=None, snapshot=None):
        self.args = args
        self.run_log = run_log
        self.request = request
        self.snapshot = snapshot

    def _plan_for(self, **overrides):
        options = dict(vars(self.args))
        options.update(overrides)
        if self.snapshot is not None:
            return EidPairPlanContext.from_snapshot(
                self.snapshot, options, run_log=self.run_log).plan()
        if self.request is not None:
            return EidPairPlanContext.from_request(
                self.request, self.run_log, options=options).plan()
        return plan_eid_pairs(SimpleNamespace(**options), self.run_log)

    def _planned(self):
        has_intra = bool(str(getattr(self.args, "pair_spec", "") or "").strip())
        has_xboard = bool(str(getattr(self.args, "xboard_pair_spec", "") or "").strip())
        if not (has_intra and has_xboard):
            return self._plan_for()
        _, intra_ranks, intra_pairs = self._plan_for(mode="d2d")
        modes = args_mode_list(self.args)
        xboard_mode = modes[0] if modes and modes[0] in XBOARD_MODES else "d2d"
        _, xboard_ranks, xboard_pairs = self._plan_for(
            mode=xboard_mode, pair_spec="")
        return (None, unique_ints([*(intra_ranks or []), *(xboard_ranks or [])]),
                [*(intra_pairs or []), *(xboard_pairs or [])])

    def run(self):
        modes = args_mode_list(self.args)
        if getattr(self.args, "machine_type", None) is not None:
            commands, ranks, pairs = self.run_physical_port()
        elif modes and modes[0] in UBOE_MODES:
            if modes[0] == UBOE_XBOARD_MODE:
                commands, ranks, pairs = self.run_uboe_xboard()
            else:
                commands, ranks, pairs = self.run_uboe()
        else:
            _, ranks, pairs = self._planned()
            pairs = UrmaShowResolver(UrmaCommandExecutor(self.args)).fill(pairs)
            builder = UrmaCommandBuilder(self.args)
            commands = builder.plan_commands(pairs)
        self.commands = commands
        self.ranks = ranks
        self.pairs = pairs
        return self._emit(commands, ranks, pairs)

    def run_uboe(self):
        from sprinkler.auto.bandwidth.uboe.pairs import plan_uboe_pairs
        from sprinkler.auto.bandwidth.uboe.commands import UboeCommandBuilder
        if getattr(self.args, "_snapshot", None) is not None:
            from sprinkler.auto.bandwidth.uboe.planner import plan_uboe_for_target
            ranks, pairs, executor = plan_uboe_for_target(
                self.args, self.args._snapshot.target)
            try:
                builder = UboeCommandBuilder(self.args)
                return builder.plan_commands(pairs), ranks, pairs
            finally:
                executor.close()
        ranks, pairs = plan_uboe_pairs(self.args)
        builder = UboeCommandBuilder(self.args)
        return builder.plan_commands(pairs), ranks, pairs

    def run_uboe_xboard(self):
        from sprinkler.auto.bandwidth.uboe.pairs import plan_uboe_xboard_pairs
        from sprinkler.auto.bandwidth.uboe.commands import UboeCommandBuilder
        targets = self.request.targets if self.request is not None else None
        ranks, pairs = plan_uboe_xboard_pairs(self.args, targets=targets)
        builder = UboeCommandBuilder(self.args)
        return builder.plan_commands(pairs), ranks, pairs

    def run_physical_port(self):
        from sprinkler.auto.bandwidth.urma.physical_port import (
            validate_phy_port_args, resolve_physical_port_pairs,
            auto_discover_pairs, discover_port_specs, macros_to_port_specs)

        validate_phy_port_args(self.args)
        pair_spec = str(getattr(self.args, "pair_spec", "") or "").strip()
        snapshot = getattr(self.args, "_snapshot", None)
        base_pairs = auto_discover_pairs(
            host_device_pairs=snapshot.host_device_pairs if snapshot is not None else None,
            pair_spec=pair_spec or None)
        if snapshot is not None:
            for pair in base_pairs:
                pair["execution_host"] = snapshot.target.host
        failed_pairs = [p for p in base_pairs if not p.get("ok", True)]
        ok_pairs = [p for p in base_pairs if p.get("ok", True)]
        ranks = sorted({p.get("client_rank") for p in base_pairs}
                       | {p.get("server_rank") for p in base_pairs})
        machine_type = getattr(self.args, "machine_type", None)
        port_groups = discover_port_specs(
            self.args, run_log=self.run_log,
            topology=snapshot.topology if snapshot is not None else None)
        resolver = UrmaShowResolver(UrmaCommandExecutor(self.args))
        all_expanded = list(failed_pairs)
        for udie, macros in port_groups:
            specs = macros_to_port_specs(udie, macros, machine_type)
            expanded = resolve_physical_port_pairs(
                ok_pairs, resolver, self.args, target_specs=specs)
            all_expanded.extend(expanded)
        pairs = resolver.fill(all_expanded)
        builder = UrmaCommandBuilder(self.args)
        return builder.plan_commands(pairs), ranks, pairs

    def _emit(self, commands, ranks, pairs):
        if getattr(self.args, "_snapshot", None) is None:
            self.run_log.write_results(commands)
        pair_text = ",".join(dict.fromkeys(str(pair.get("kind") or "") for pair in pairs if pair.get("kind")))
        host_text = ",".join(dict.fromkeys(execution_host(pair) for pair in pairs)) or "local"
        self.run_log.info(f"pair={pair_text or 'unknown'} host={host_text} "
                          f"rank={','.join(str(rank) for rank in ranks)} "
                          f"pair_total={len(pairs)} command_total={len(commands)}")
        for item in commands:
            level = "INFO" if item.get("ready") else "WARN"
            role_name = str(item.get("role") or "").lower()
            role = {"listener": "SERVER", "client": "CLIENT", "not_executable": "SKIP"}.get(role_name, "COMMAND")
            side = "server" if item.get("role") == "listener" else "client"
            target = pair_side_text(item, side) or str(item.get("command_target") or "")
            target = target.rsplit(":", 1)[-1]
            parts = [f"{role}:{target}"]
            reason = display_reason(item.get("reason") or item.get("stderr"))
            if reason:
                parts.append(f"reason={reason}")
            if item.get("cmd"):
                parts.append(f"cmd={item.get('cmd')}")
            self.run_log.log(level, " ".join(parts))
        passed = sum(1 for item in commands if self.run_log.formatter.result_ok(item))
        self.run_log.auto_details(CHECK_ID, passed, len(commands))
        self.run_log.finish_log_dir()
        return 0 if passed == len(commands) else 1

def urma_cmd_execute(args):
    run_log = RunLog(args, default_check_id=CHECK_ID)
    run_log.info(f"log_dir={run_log.path}")
    try:
        request = _request_from_args(args, "urma_cmd")
        result = run_feature(request, run_log=run_log)
    except Exception as exc:
        return run_log.fail_error(CHECK_ID, exc)
    if not result.targets and result.errors:
        return run_log.fail_error(CHECK_ID, RuntimeError("; ".join(result.errors)))
    return int(result.data.get("rc", 0 if result.ok else 1))


@register_feature(
    "urma_cmd", target_type="cpu_os", supports_local=True,
    option_names=URMA_REQUEST_OPTIONS, connection_type="ssh_os")
def urma_cmd_request(request, run_log=None):
    settings = _command_settings(request)
    if run_log is None:
        run_log = RunLog(settings, default_check_id=CHECK_ID)
    try:
        modes = args_mode_list(settings)
        if UBOE_XBOARD_MODE in modes:
            return RunResult(
                feature=request.feature, ok=False,
                errors=["-mode uboe-xboard 已迁移到 -cluster-bw，当前暂不支持"])
        if any(not target.is_local for target in request.targets):
            return _run_remote_control_command(request, settings, run_log)
        action = UrmaCommandAction(settings, run_log, request=request)
        rc = action.run()
    except Exception as exc:
        return RunResult(feature=request.feature, ok=False, errors=[str(exc)])
    return RunResult(
        feature=request.feature, ok=rc == 0,
        targets=list(getattr(action, "commands", []) or []),
        data={"rc": rc},
    )


def _run_remote_control_command(request, settings, run_log):
    def run_one(target):
        target_errors = []
        commands = []
        try:
            snapshot = collect_target_snapshot(target, settings)
            target_request = replace(request, targets=(target,))
            target_settings = SimpleNamespace(**vars(settings))
            target_settings._snapshot = snapshot
            target_settings._request = target_request
            action = UrmaCommandAction(
                target_settings, run_log, request=target_request, snapshot=snapshot)
            rc = action.run()
            commands = list(getattr(action, "commands", []) or [])
        except Exception as exc:
            rc = 1
            target_errors.append(str(exc))
        summary = {
            "target": target.label(), "host": target.host, "port": target.port,
            "ok": rc == 0 and not target_errors,
            "command_total": len(commands), "errors": list(target_errors),
        }
        return summary, commands, target_errors

    targets = list(request.targets)
    outcomes = run_parallel(
        targets, run_one, workers=getattr(settings, "parallel", None), label="urma-cmd")
    target_results = [summary for summary, _, _ in outcomes]
    all_commands = [command for _, commands, _ in outcomes for command in commands]
    errors = [f"{summary['host']}: {error}"
              for summary, _, target_errors in outcomes for error in target_errors]
    if run_log is not None:
        run_log.write_results(all_commands)
    ok = bool(target_results) and all(item["ok"] for item in target_results)
    return RunResult(
        feature=request.feature, ok=ok, targets=all_commands,
        data={"rc": 0 if ok else 1, "target_results": target_results},
        errors=errors,
    )
