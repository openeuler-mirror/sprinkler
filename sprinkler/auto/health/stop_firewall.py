"""
防火墙检测与关闭
功能: 检测 firewalld/iptables 状态，如果检测到未关闭则提示用户选择是否关闭
"""

import sys
from dataclasses import replace

from sprinkler.base.log import RunLog
from sprinkler.cli_adapter import request_from_args
from sprinkler.execution import (
    RunResult,
    execute_commands,
    register_feature,
    run_feature,
)

SERVICES = ("firewalld", "iptables.service")
STOP_COMMANDS = (
    ("systemctl stop firewalld", "停止firewalld服务"),
    ("systemctl disable firewalld.service", "禁用firewalld服务开机自启"),
    ("systemctl stop iptables.service", "停止iptables服务"),
)


def _node_label(target):
    return str(getattr(target, "name", "") or getattr(target, "host", "") or "target")


def _service_status(name, result):
    stdout = str(result.get("stdout") or "")
    for line in stdout.splitlines():
        if "Active:" in line:
            parts = line.strip().split()
            if len(parts) >= 2:
                status = parts[1].strip().rstrip("()")
                return {
                    "name": name,
                    "enabled": status == "active",
                    "enabled_legacy": status,
                    "detail": line.strip(),
                    "unknown": False,
                }
    rc = result.get("rc", -1)
    try:
        rc = int(rc)
    except (TypeError, ValueError):
        rc = -1
    if rc == 127:
        text = str(result.get("stderr") or "").lower()
        if "not found" in text or "no such file" in text:
            return None
    return {
        "name": name,
        "enabled": False,
        "enabled_legacy": "unknown",
        "detail": f"exit code: {rc}",
        "unknown": True,
    }


def _status_lines(services, all_inactive):
    lines = []
    for service in services:
        name_cn = "firewalld" if service["name"] == "firewalld" else "iptables"
        if service.get("unknown"):
            status_cn = "状态未知"
        else:
            status_cn = "运行中" if service["enabled"] else "已关闭"
        lines.append(f" {name_cn} {status_cn}")
    lines.append("=" * 40)
    if all_inactive:
        lines.append("防火墙已全部关闭")
    elif any(service.get("unknown") for service in services):
        lines.append("防火墙状态未知，无法确认")
    else:
        lines.append("防火墙未关闭！")
    return lines


def _request_from_args(args, stop=False):
    return request_from_args(args, "stop_firewall", options={"stop": bool(stop)})


@register_feature("stop_firewall", target_type="cpu_os", option_names=("stop",))
def _run_request(request, run_log=None):
    do_stop = bool(request.options.get("stop", False))
    check_commands = [f"systemctl status {name}" for name in SERVICES]
    try:
        check_results = execute_commands(request, check_commands, run_log=run_log) or []
    except Exception as exc:
        return RunResult(feature=request.feature, ok=False, errors=[str(exc)])
    expected = len(request.targets) * len(check_commands)
    if len(check_results) != expected:
        return RunResult(
            feature=request.feature, ok=False,
            errors=[f"执行结果数量异常: 期望 {expected}，实际 {len(check_results)}"])

    statuses = []
    errors = []
    for index, target in enumerate(request.targets):
        batch = check_results[index * len(check_commands):(index + 1) * len(check_commands)]
        services = []
        for name, result in zip(SERVICES, batch):
            status = _service_status(name, result)
            if status is not None:
                services.append(status)
        unknown = [service["name"] for service in services if service.get("unknown")]
        for name in unknown:
            errors.append(f"[{_node_label(target)}] 防火墙状态查询失败: {name}")
        any_active = any(service["enabled"] for service in services)
        all_inactive = not unknown and all(not service["enabled"] for service in services)
        statuses.append((services, any_active, all_inactive))

    pending = [index for index, (_, any_active, _) in enumerate(statuses)
               if do_stop and any_active]
    stop_outcomes = {}
    if pending:
        stop_commands = [command for command, _ in STOP_COMMANDS]
        pending_request = replace(
            request, targets=tuple(request.targets[index] for index in pending))
        try:
            flat_stop_results = execute_commands(
                pending_request, stop_commands, run_log=run_log) or []
        except Exception as exc:
            for index in pending:
                stop_outcomes[index] = {"error": str(exc)}
        else:
            step = len(STOP_COMMANDS)
            for pos, index in enumerate(pending):
                stop_results = flat_stop_results[pos * step:(pos + 1) * step]
                if len(stop_results) != len(STOP_COMMANDS):
                    stop_outcomes[index] = {"count_error": True}
                else:
                    stop_outcomes[index] = {"stop_results": stop_results}
            after_pending = [
                index for index in pending
                if "stop_results" in stop_outcomes[index]
            ]
            if after_pending:
                after_request = replace(
                    request,
                    targets=tuple(request.targets[index] for index in after_pending))
                try:
                    flat_after_results = execute_commands(
                        after_request, check_commands, run_log=run_log) or []
                except Exception as exc:
                    for index in after_pending:
                        stop_outcomes[index]["after_results"] = []
                        stop_outcomes[index]["after_error"] = str(exc)
                else:
                    check_step = len(check_commands)
                    for pos, index in enumerate(after_pending):
                        after_results = flat_after_results[
                            pos * check_step:(pos + 1) * check_step]
                        stop_outcomes[index]["after_results"] = after_results
                        stop_outcomes[index]["after_error"] = ""

    all_results = list(check_results)
    rows = []
    all_ok = True
    for index, target in enumerate(request.targets):
        node = _node_label(target)
        services, any_active, all_inactive = statuses[index]
        status_unknown = any(service.get("unknown") for service in services)
        row = {
            "node": node,
            "services": services,
            "any_active": any_active,
            "all_inactive": all_inactive,
            "stop_results": [],
            "after": [],
            "stopped": all_inactive,
        }

        if do_stop and any_active:
            outcome = stop_outcomes[index]
            if "error" in outcome:
                error = outcome["error"]
                rows.append({**row, "ok": False, "error": error})
                errors.append(f"[{node}] 关闭防火墙异常: {error}")
                all_ok = False
                continue
            if outcome.get("count_error"):
                row["error"] = "关闭防火墙命令结果数量异常"
                row["ok"] = False
                rows.append(row)
                errors.append(f"[{node}] 关闭防火墙命令结果数量异常")
                all_ok = False
                continue
            stop_results = outcome["stop_results"]
            all_results.extend(stop_results)
            for (command, description), result in zip(STOP_COMMANDS, stop_results):
                row["stop_results"].append({
                    "command": command,
                    "description": description,
                    "ok": bool(result.get("ok")),
                    "error": str(result.get("stderr") or result.get("stdout") or "").strip(),
                })
                if not result.get("ok"):
                    errors.append(f"[{node}] {command}: "
                                  f"{row['stop_results'][-1]['error'] or '执行失败'}")

            after_results = outcome["after_results"]
            if outcome["after_error"]:
                errors.append(f"[{node}] 复查防火墙状态失败: {outcome['after_error']}")
            all_results.extend(after_results)
            after_services = []
            if len(after_results) == len(check_commands):
                for name, result in zip(SERVICES, after_results):
                    status = _service_status(name, result)
                    if status is not None:
                        after_services.append(status)
            else:
                errors.append(f"[{node}] 复查防火墙状态结果不完整")
            row["after"] = after_services
            after_unknown = [
                service["name"] for service in after_services if service.get("unknown")]
            for name in after_unknown:
                errors.append(f"[{node}] 复查防火墙状态查询失败: {name}")
            row["stopped"] = (bool(after_services) and not after_unknown
                              and all(not service["enabled"]
                                      for service in after_services))
            if not row["stopped"]:
                errors.append(f"[{node}] 关闭后防火墙仍未全部关闭")

        if do_stop and any_active:
            row["ok"] = row["stopped"] and all(
                item["ok"] for item in row["stop_results"]) and not status_unknown
        else:
            row["ok"] = row["stopped"] if do_stop else all_inactive
        all_ok = all_ok and row["ok"]
        rows.append(row)

    return RunResult(
        feature=request.feature,
        ok=bool(rows) and all_ok,
        data={"rows": rows,
              "any_active": any(row["any_active"] for row in rows),
              "all_inactive": all(row["all_inactive"] for row in rows)},
        targets=all_results,
        errors=errors,
    )


def _prompt_for_stop():
    print("检测到防火墙未关闭，是否立即关闭？[Y/n]: ", end="", flush=True)
    try:
        answer = sys.stdin.readline().strip().lower()
    except (EOFError, KeyboardInterrupt):
        answer = ""
    return answer in ("", "y", "yes")


def stop_firewall_check(args) -> int:
    log = RunLog(args, "firewall")
    print(f"日志目录: {log.path}")
    log.info("=" * 40)
    log.info(" 检查防火墙状态")
    try:
        request = _request_from_args(args)
    except Exception as exc:
        log.fail(str(exc))
        log.finish_log_dir()
        return 1

    result = run_feature(request, run_log=log)
    rows = (result.data or {}).get("rows") or []
    if not rows:
        log.fail("; ".join(result.errors) or "执行失败")
        log.finish_log_dir()
        return 1
    for row in rows:
        if len(rows) > 1:
            log.info(f"节点：{row['node']}")
        for line in _status_lines(row["services"], row["all_inactive"]):
            log.info(line)
    if not any(row["any_active"] for row in rows):
        if not result.ok:
            for error in result.errors:
                log.fail(error)
        log.finish_log_dir()
        return 0 if result.ok else 1

    if not _prompt_for_stop():
        log.info("用户选择不关闭防火墙")
        log.finish_log_dir()
        return 1
    log.info("用户选择关闭防火墙")
    stop_request = replace(request, options={**request.options, "stop": True})
    stop_result = run_feature(stop_request, run_log=log)
    rows = (stop_result.data or {}).get("rows") or []
    if not rows:
        log.fail("; ".join(stop_result.errors) or "关闭防火墙失败")
        log.finish_log_dir()
        return 1

    for row in rows:
        if len(rows) > 1:
            log.info(f"节点：{row['node']}")
        for item in row["stop_results"]:
            log.info(f"执行: {item['description']}")
            log.info(f"命令: {item['command']}")
            if item["ok"]:
                log.ok(f"执行成功: {item['command']}")
            else:
                log.fail(f"执行失败: {item['command']}")
                if item["error"]:
                    log.fail(f"错误信息: {item['error']}")
        log.info("=" * 40)
        log.info("关闭完成，再次检测防火墙状态...")
        for line in _status_lines(row["after"], row["stopped"]):
            log.info(line)
        if row["stopped"]:
            log.ok("防火墙已全部关闭")
        else:
            log.fail("命令已执行但防火墙仍未关闭，请手动检查")
    log.finish_log_dir()
    return 0 if stop_result.ok else 1
