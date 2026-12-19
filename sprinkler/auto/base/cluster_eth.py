from dataclasses import replace

from sprinkler.base.log import RunLog
from sprinkler.cli_adapter import request_from_args
from sprinkler.execution import (
    RunResult,
    execute_commands,
    register_feature,
    run_feature,
)

GET_IF_COMMAND = "ip route show default | awk '{for(i=1;i<=NF;i++) if($i==\"dev\") print $(i+1)}'"


def extract_interface_names(stdout: str) -> list[str]:
    if not stdout:
        return []
    return stdout.split()


def _request_from_args(args):
    return request_from_args(args, "cluster_eth")


def _node_text(result):
    node = result.get("cabinet_name", "") or result.get("host", "unknown")
    target = result.get("target", "")
    number = target.rsplit(":n", 1)[-1]
    if number == target:
        number = ""
    return node, number


@register_feature("cluster_eth", target_type="cpu_os")
def _run_request(request, run_log=None):
    try:
        results = execute_commands(request, [GET_IF_COMMAND], run_log=run_log) or []
    except Exception as exc:
        return RunResult(feature=request.feature, ok=False, errors=[str(exc)])

    rows = []
    all_interface_names = []
    errors = []
    all_ok = True
    for result in results:
        node, number = _node_text(result)
        if result.get("rc", -1) != 0:
            error = result.get("stderr") or "执行失败"
            rows.append({"node": node, "number": number, "ok": False,
                         "interfaces": [], "error": error})
            errors.append(f"[{node}] OS{number}: {error}")
            all_ok = False
            continue
        interfaces = extract_interface_names(result.get("stdout") or "")
        rows.append({"node": node, "number": number, "ok": True,
                     "interfaces": interfaces, "error": ""})
        all_interface_names.extend(interfaces)

    return RunResult(
        feature=request.feature,
        ok=bool(rows) and all_ok,
        data={"rows": rows,
              "interfaces": sorted(set(all_interface_names))},
        targets=list(results),
        errors=errors,
    )


def _log_result(run_log: RunLog, result: RunResult):
    for row in (result.data or {}).get("rows") or []:
        if not row["ok"]:
            run_log.fail(f"[{row['node']}] OS{row['number']}: {row['error']}")
        elif row["interfaces"]:
            run_log.info(f"[{row['node']}] OS{row['number']}: "
                         f"{', '.join(row['interfaces'])}")


def get_interfaces_from_nodes(args, run_log: RunLog, targets=None):
    request = _request_from_args(args)
    if targets is not None:
        request = replace(request, targets=tuple(targets))
    result = run_feature(request, run_log=run_log)
    if not (result.data or {}).get("rows") and result.errors:
        run_log.fail("; ".join(result.errors))
        return []
    _log_result(run_log, result)
    return (result.data or {}).get("interfaces") or []


def cluster_eth(args):
    run_log = RunLog(args, "cluster-eth")
    run_log.info("开始检查集群网卡配置")

    interface_names = get_interfaces_from_nodes(args, run_log)
    iface_str = ",".join(interface_names) if interface_names else ""

    if iface_str:
        run_log.info(f"集群网卡信息汇总: {iface_str}")
        run_log.info(f"导入环境变量方式: export HCCL_SOCKET_IFNAME={iface_str}")
    else:
        run_log.fail("未发现任何网卡")
