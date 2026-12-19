from sprinkler.base.log import RunLog
from sprinkler.connect.targets import TargetContext
from sprinkler.execution import (
    RunRequest,
    RunResult,
    execute_commands,
    register_feature,
    run_feature,
)
from sprinkler.utils.utils import positive_int_or_default

CHECK_ID = "check_version"
VERSION_COMMAND = "source /etc/profile; /opt/bmc/skynet/lua /opt/bmc/apps/cli/service/ipmcget.lua -d version"
BMC_TYPES = ["cpu-bmc", "npu-bmc", "sfu-bmc", "roce-bmc"]
BMC_TYPE_TO_TARGET_TYPE = {
    "cpu-bmc": "cpu_bmc",
    "npu-bmc": "npu_bmc",
    "sfu-bmc": "sfu_bmc",
    "roce-bmc": "roce_bmc",
}


def _collect_targets(args, run_log: RunLog):
    targets = []
    try:
        target_ctx = TargetContext(args)
    except Exception as exc:
        run_log.warn(f"no BMC targets: {exc}")
        return targets
    for bmc_type in BMC_TYPES:
        target_type = BMC_TYPE_TO_TARGET_TYPE[bmc_type]
        try:
            found = target_ctx.get_targets(target_type)
        except Exception as exc:
            run_log.warn(f"no {bmc_type} targets: {exc}")
            continue
        if not found:
            run_log.warn(f"no {bmc_type} targets found")
            continue
        targets.extend(found)
    return targets


def _build_request(args, targets):
    return RunRequest(
        feature="check_version",
        targets=tuple(targets),
        options={},
        parallel=positive_int_or_default(getattr(args, "parallel", None), 8, "-parallel"),
        timeout=positive_int_or_default(getattr(args, "timeout", None), 60, "-timeout"),
        connect_timeout=positive_int_or_default(
            getattr(args, "connect_timeout", None), 4, "-connect-timeout"),
        connection_type="ssh_bmc",
    )


@register_feature(
    "check_version", target_type="cpu_bmc", supports_local=False,
    connection_type="ssh_bmc")
def _run_request(request, run_log=None):
    try:
        results = execute_commands(request, [VERSION_COMMAND], run_log=run_log) or []
    except Exception as exc:
        return RunResult(feature=request.feature, ok=False, errors=[str(exc)])
    errors = [
        f"{result.get('target') or result.get('host') or 'target'}: "
        f"{result.get('error_type') or 'command'}"
        for result in results
        if not result.get("ok")
    ]
    return RunResult(
        feature=request.feature,
        ok=bool(results) and all(result.get("ok") for result in results),
        targets=list(results),
        errors=errors,
    )


def check_version_exec(args) -> int:
    """Execute BMC version batch check."""
    run_log = RunLog(args, default_check_id=CHECK_ID)
    run_log.info(f"log_dir={run_log.path}")
    targets = _collect_targets(args, run_log)
    if not targets:
        run_log.ok("check_version completed successfully for all 0 targets")
        return 0

    try:
        request = _build_request(args, targets)
        result = run_feature(request, run_log=run_log)
    except Exception as exc:
        return run_log.fail_error(CHECK_ID, exc)

    success_count = 0
    fail_count = 0
    for item in result.targets:
        target_name = item.get("target", "unknown")
        if item.get("ok"):
            success_count += 1
            stdout = item.get("stdout", "").strip()
            run_log.ok(f"  {target_name}: {stdout}")
        else:
            fail_count += 1
            error_type = item.get("error_type", "unknown")
            reason = item.get("stderr", "")
            run_log.fail(f"  {target_name}: FAIL - {error_type} {reason}")

    if fail_count > 0:
        run_log.fail(f"check_version completed with {fail_count} failures")
        return 1
    run_log.ok(f"check_version completed successfully for all {success_count} targets")
    return 0
