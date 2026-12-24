from sprinkler.base.log import RunLog
from sprinkler.connect.base import ResultProcessor
from sprinkler.connect.targets import TargetContext
from sprinkler.execution import (
    RunRequest,
    RunResult,
    execute_commands,
    register_feature,
    run_feature,
)
from sprinkler.utils.utils import positive_int_or_default


CHECK_ID = "ssh_check"
CHECK_MARKER = "__SPRINKLER_SSH_OK__"
ASSET_CATEGORY_BY_KIND = {
    "cpu_os": "cpu",
    "cpu_bmc": "cpu",
    "npu_bmc": "npu",
    "sfu_bmc": "sfu",
    "sfu_com": "sfu",
    "roce_bmc": "RoCE",
    "roce_com": "RoCE",
}
ENDPOINT_BY_KIND = {
    "cpu_os": "os",
    "cpu_bmc": "bmc",
    "npu_bmc": "bmc",
    "sfu_bmc": "bmc",
    "sfu_com": "com",
    "roce_bmc": "bmc",
    "roce_com": "com",
}


class SSHCheckResultView:
    def __init__(self, formatter):
        self.formatter = formatter

    def target(self, result: dict):
        return str(result.get("target") or "target")

    def summary(self, result: dict, level: str):
        parts = [
            f"sheet={result.get('sheet', '')}",
            f"subsystem={result.get('subsystem', '')}",
            f"target={self.target(result)}",
            f"host={result.get('host', '')}",
            f"category={result.get('category') or result.get('error_type') or 'unknown'}",
            f"reason={result.get('reason', '')}",
        ]
        return " ".join(parts)

    def output_blocks(self, result: dict, ok: bool, show_output: bool):
        return []


class SSHCheckTargetSelector:
    TARGET_TYPES = ("cpu_os", "cpu_bmc", "npu_bmc", "sfu_bmc", "sfu_com",
                    "roce_bmc", "roce_com")
    GROUP_TYPES = {
        "bmc": ("cpu_bmc", "sfu_bmc", "roce_bmc"),
        "sfu": ("sfu_bmc", "sfu_com"),
        "roce": ("roce_bmc", "roce_com"),
    }

    def __init__(self, args, target_ctx=None):
        self.args = args
        self.target_ctx = target_ctx or TargetContext(args)

    def targets(self):
        types = self.target_types()
        if len(types) == 1:
            return self.target_ctx.get_targets(types[0])
        return self.target_ctx.get_targets_by_types(types)

    def target_types(self):
        target_type = str(getattr(self.args, "target_type", "cpu-os") or "cpu-os").strip().replace("-", "_").lower()
        if target_type == "all":
            return self.TARGET_TYPES
        if target_type in self.GROUP_TYPES:
            return self.GROUP_TYPES[target_type]
        if target_type not in self.TARGET_TYPES:
            raise ValueError(f"-target-type {target_type.replace('_', '-')} is not supported")
        return (target_type,)


def _check_result(target, result: dict):
    item = dict(result)
    meta = dict(target.meta or {})
    kind = str(meta.get("kind") or "cpu_os")
    item["target"] = item.get("target") or target.label()
    item["host"] = item.get("host") or target.host
    item["port"] = item.get("port") or target.port
    item["user"] = item.get("user") or target.user
    ok = bool(result.get("ok")) and CHECK_MARKER in str(result.get("stdout") or "")
    category = "ok" if ok else str(result.get("error_type") or "unknown")
    reason = "login ok" if ok else ResultProcessor().first_reason(result)
    if result.get("ok") and not ok:
        category = "command"
        reason = "check marker missing"

    item["ok"] = ok
    item["category"] = category
    item["reason"] = reason
    item["sheet"] = meta.get("sheet") or meta.get("cabinet_name") or ""
    item["subsystem"] = meta.get("subsystem") or kind
    item["asset_category"] = meta.get("asset_category") or ASSET_CATEGORY_BY_KIND.get(kind, "")
    item["endpoint"] = meta.get("endpoint") or ENDPOINT_BY_KIND.get(kind, "")
    item["tcp_ok"] = None
    item["ssh_ok"] = bool(result.get("ok"))
    return item


def execute(args):
    run_log = RunLog(args, default_check_id=CHECK_ID)
    run_log.info(f"log_dir={run_log.path}")
    try:
        targets = SSHCheckTargetSelector(args).targets()
        request = _build_request(args, targets)
        result = run_feature(request, run_log=run_log)
    except Exception as exc:
        return run_log.fail_error(CHECK_ID, exc)
    if not result.targets and result.errors:
        return run_log.fail_error(CHECK_ID, RuntimeError("; ".join(result.errors)))

    return run_log.finish_results(CHECK_ID, result.targets, SSHCheckResultView(run_log.formatter))


def _build_request(args, targets):
    return RunRequest(
        feature="ssh_check",
        targets=tuple(targets),
        options={},
        parallel=positive_int_or_default(getattr(args, "parallel", None), 8, "-parallel"),
        timeout=positive_int_or_default(getattr(args, "timeout", None), 60, "-timeout"),
        connect_timeout=positive_int_or_default(
            getattr(args, "connect_timeout", None), 4, "-connect-timeout"),
        connection_type="ssh_os",
    )


@register_feature("ssh_check", target_type="cpu_os", supports_local=False)
def _run_request(request, run_log=None):
    try:
        raw_results = execute_commands(request, [f"echo {CHECK_MARKER}"], run_log=run_log)
        if len(raw_results or []) != len(request.targets):
            raise ValueError(
                f"执行结果数量异常: 期望 {len(request.targets)}，实际 {len(raw_results or [])}")
        results = [_check_result(target, result)
                   for target, result in zip(request.targets, raw_results)]
    except Exception as exc:
        return RunResult(feature=request.feature, ok=False, errors=[str(exc)])
    errors = [
        f"{result.get('target') or result.get('host') or 'target'}: "
        f"{result.get('reason') or result.get('error_type') or 'unknown'}"
        for result in results
        if not result.get("ok")
    ]
    return RunResult(
        feature=request.feature,
        ok=bool(results) and all(result.get("ok") for result in results),
        targets=list(results),
        errors=errors,
    )
