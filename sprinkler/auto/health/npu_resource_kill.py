"""
Kill all processes that are occupying the NPU.
"""

import re
from collections import defaultdict
from dataclasses import replace
from typing import Dict, List

from sprinkler.base.log import RunLog
from sprinkler.cli_adapter import request_from_args
from sprinkler.execution import (
    RunResult,
    execute_commands,
    register_feature,
    run_feature,
)


def parse_npu_processes(stdout: str) -> List[Dict[str, str]]:
    lines = str(stdout or "").splitlines()
    processes = []
    in_process_section = False

    for line in lines:
        stripped = line.strip()

        if 'Process id' in stripped and 'Process name' in stripped:
            in_process_section = True
            continue

        if not in_process_section:
            continue
        if stripped.startswith('+') or not stripped:
            continue

        if 'No running processes' in stripped:
            continue

        match = re.match(r'\|\s*(\d+)\s+\|\s*(\d+)\s+\|\s*(\S+)', stripped)
        if match:
            npu_id, pid, name = match.groups()
            processes.append({
                'npu_id': npu_id,
                'pid': pid,
                'name': name
            })

    return processes


def _unique_processes(processes):
    seen_pids = set()
    unique = []
    for process in processes:
        if process["pid"] not in seen_pids:
            seen_pids.add(process["pid"])
            unique.append(process)

    by_name = defaultdict(list)
    for process in unique:
        by_name[process["name"]].append(process)
    groups = [
        {"name": name, "count": len(procs), "pids": [p["pid"] for p in procs]}
        for name, procs in by_name.items()
    ]
    return unique, groups


def _node_label(target):
    return str(getattr(target, "name", "") or getattr(target, "host", "") or "target")


def _request_from_args(args):
    return request_from_args(args, "npu_resource_kill")


@register_feature("npu_resource_kill", target_type="cpu_os")
def _run_request(request, run_log=None):
    try:
        query_results = execute_commands(request, ["npu-smi info"], run_log=run_log) or []
    except Exception as exc:
        return RunResult(feature=request.feature, ok=False,
                         errors=[f"执行npu-smi info失败: {exc}"])

    all_results = list(query_results)
    rows = []
    errors = []
    all_ok = True
    for target, result in zip(request.targets, query_results):
        node = _node_label(target)
        if not result.get("ok"):
            message = str(result.get("stderr") or result.get("stdout") or
                          result.get("error_type") or "执行失败").strip()
            rows.append({"node": node, "ok": False, "error": message,
                         "processes": [], "groups": [], "killed": [], "failed": []})
            errors.append(f"[{node}] 获取NPU进程列表失败: {message}")
            all_ok = False
            continue

        try:
            processes = parse_npu_processes(str(result.get("stdout") or ""))
        except Exception as exc:
            rows.append({"node": node, "ok": False, "error": str(exc),
                         "processes": [], "groups": [], "killed": [], "failed": []})
            errors.append(f"[{node}] 解析NPU进程列表失败: {exc}")
            all_ok = False
            continue

        unique, groups = _unique_processes(processes)
        if not unique:
            rows.append({"node": node, "ok": True, "error": "",
                         "processes": [], "groups": [], "killed": [], "failed": []})
            continue

        kill_request = replace(request, targets=(target,), parallel=1)
        commands = [f"kill -9 {process['pid']}" for process in unique]
        try:
            kill_results = execute_commands(kill_request, commands, run_log=run_log) or []
        except Exception as exc:
            rows.append({"node": node, "ok": False, "error": str(exc),
                         "processes": unique, "groups": groups, "killed": [], "failed": []})
            errors.append(f"[{node}] 终止NPU进程失败: {exc}")
            all_ok = False
            continue
        all_results.extend(kill_results)

        killed = []
        failed = []
        for process, kill_result in zip(unique, kill_results):
            if kill_result.get("ok"):
                killed.append(process)
            else:
                failed.append({
                    **process,
                    "message": str(kill_result.get("stderr") or kill_result.get("stdout") or
                                   kill_result.get("error_type") or "kill 失败").strip(),
                })
        rows.append({"node": node, "ok": True, "error": "", "processes": unique,
                     "groups": groups, "killed": killed, "failed": failed})

    return RunResult(
        feature=request.feature,
        ok=bool(rows) and all_ok,
        data={
            "rows": rows,
            "killed_count": sum(len(row["killed"]) for row in rows),
            "found_count": sum(len(row["processes"]) for row in rows),
        },
        targets=all_results,
        errors=errors,
    )


def npu_resource_kill(args) -> int:
    run_log = RunLog(args, "npu_resource_kill")
    run_log.info("开始NPU资源释放：从 npu-smi info 获取占用进程并终止")

    try:
        request = _request_from_args(args)
    except Exception as exc:
        run_log.fail(str(exc))
        run_log.finish_log_dir()
        return 1

    result = run_feature(request, run_log=run_log)
    rows = (result.data or {}).get("rows") or []
    if not rows:
        run_log.fail("; ".join(result.errors) or "执行失败")
        run_log.finish_log_dir()
        return 1

    for row in rows:
        if not row["ok"]:
            run_log.fail(f"[{row['node']}] {row['error']}")
        for group in row["groups"]:
            run_log.info(f"进程 '{group['name']}'：发现 {group['count']} 个实例")
        for process in row["killed"]:
            run_log.info(f"  已终止 PID {process['pid']} (NPU {process['npu_id']})")
        for process in row["failed"]:
            run_log.info(f"  PID {process['pid']} 终止失败: {process['message']}")

    killed = (result.data or {}).get("killed_count", 0)
    if killed > 0:
        run_log.ok(f"NPU资源释放完成，共终止 {killed} 个进程")
    else:
        run_log.info("未找到需要终止的NPU占用进程")
    run_log.finish_log_dir()
    return 0 if result.ok else 1
