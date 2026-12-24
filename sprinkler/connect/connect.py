from sprinkler.arguments import get_args
from sprinkler.base.log import RunLog
from sprinkler.connect.connection_runner import CONNECTION_TYPE_BY_KIND, normalize_commands
from sprinkler.connect.targets import TargetContext
from sprinkler.execution import RunRequest, RunResult, execute_commands
from sprinkler.utils.utils import positive_int_or_default

CONNECTION_MODES = {
    kind: {"connection_type": connection_type, "target_type": kind}
    for kind, connection_type in CONNECTION_TYPE_BY_KIND.items()
}
# SMN serial port run commands (handled directly via smn_1213_bmc_execute)
CONNECTION_MODES.update({
    "cpu_1213_smn": {"connection_type": "smn_1213_bmc"},
    "npu_1213_smn": {"connection_type": "smn_1213_bmc"},
    "sfu_com_smn": {"connection_type": "smn_1213_bmc"},
    "cpu_bmc_smn": {"connection_type": "smn_1213_bmc"},
    "npu_bmc_smn": {"connection_type": "smn_1213_bmc"},
    "sfu_bmc_smn": {"connection_type": "smn_1213_bmc"},
})

LOCAL_CONNECT_MODES = {"cpu_os", "npu_os"}


def _run_connect_request(request, run_log=None):
    try:
        normalized = normalize_commands(None, request.options.get("commands"))
    except ValueError as exc:
        return RunResult(feature=request.feature, ok=False, errors=[str(exc)])
    try:
        results = execute_commands(request, normalized, run_log=run_log) or []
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
        data={"commands": normalized},
        targets=list(results),
        errors=errors,
    )


def _connect_request_from_args(args, mode, commands=None):
    config = CONNECTION_MODES[mode]
    if commands is None:
        commands = normalize_commands(args)
    targets = TargetContext(args).get_run_targets(
        config["target_type"], allow_local=mode in LOCAL_CONNECT_MODES)
    return RunRequest(
        feature=f"{mode}_connect",
        targets=tuple(targets),
        options={"commands": list(commands)},
        parallel=positive_int_or_default(getattr(args, "parallel", None), 8, "-parallel"),
        timeout=positive_int_or_default(getattr(args, "timeout", None), 60, "-timeout"),
        connect_timeout=positive_int_or_default(
            getattr(args, "connect_timeout", None), 4, "-connect-timeout"),
        connection_type=config["connection_type"],
    )


def _run_mode(args, mode):
    config = CONNECTION_MODES[mode]

    if config.get("connection_type") == "smn_1213_bmc":
        from sprinkler.connect.smn import smn_1213_bmc_execute
        return smn_1213_bmc_execute(args)

    run_log = RunLog(args, default_check_id=mode)
    run_log.info(f"log_dir={run_log.path or 'disabled'}")
    try:
        request = _connect_request_from_args(args, mode)
        result = _run_connect_request(request, run_log=run_log)
    except Exception as exc:
        return run_log.fail_error(mode, exc)
    if not result.targets and result.errors:
        return run_log.fail_error(mode, RuntimeError("; ".join(result.errors)))
    return run_log.finish_results(mode, result.targets)


def connect_exec():
    args = get_args()

    # PRBS 用 -ip 指定 5808 对端（-5808-front 为可选的通用连接开关）；
    # 带 -5808-front 时不能再进入 connect 模式，否则会因缺少 -cmd/-file 报错。
    if getattr(args, "prbs", False):
        return

    for mode in CONNECTION_MODES:
        if getattr(args, mode, False):
            return _run_mode(args, mode)
