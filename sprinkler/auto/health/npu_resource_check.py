import re
from typing import Dict, Optional, Tuple

from sprinkler.base.log import RunLog
from sprinkler.cli_adapter import request_from_args
from sprinkler.execution import (
    RunResult,
    execute_commands,
    register_feature,
    run_feature,
)


def _request_from_args(args):
    return request_from_args(args, "npu_resource_check")


def _node_label(target):
    return str(getattr(target, "name", "") or getattr(target, "host", "") or "target")


@register_feature("npu_resource_check", target_type="cpu_os", default_timeout=120)
def _run_request(request, run_log=None):
    try:
        results = execute_commands(request, ["npu-smi info"], run_log=run_log) or []
    except Exception as exc:
        return RunResult(feature=request.feature, ok=False,
                         errors=[f"执行npu-smi info失败: {exc}"])

    rows = []
    errors = []
    all_ok = True
    for target, result in zip(request.targets, results):
        node = _node_label(target)
        output = str(result.get("stdout") or "")
        if not result.get("ok"):
            message = str(result.get("stderr") or result.get("stdout") or
                          result.get("error_type") or "执行失败").strip()
            rows.append({"node": node, "ok": False, "devices": [], "error": message})
            errors.append(f"[{node}] npu-smi info 执行失败: {message}")
            all_ok = False
            continue
        if not output:
            rows.append({"node": node, "ok": False, "devices": [],
                         "error": "npu-smi info 无输出"})
            errors.append(f"[{node}] npu-smi info 无输出")
            all_ok = False
            continue

        device_usage = parse_npu_smi_output(output)
        if not device_usage:
            rows.append({"node": node, "ok": False, "devices": [],
                         "raw_head": output.splitlines()[:20],
                         "error": "未解析到NPU设备信息"})
            errors.append(f"[{node}] 未解析到NPU设备信息")
            all_ok = False
            continue

        devices = [
            {"device_id": device_id, "hbm_used_mb": hbm_used_mb,
             "hbm_total_mb": hbm_total_mb, "hugepages_used": hugepages_used,
             "hugepages_total": hugepages_total}
            for device_id, (hbm_used_mb, hbm_total_mb, hugepages_used, hugepages_total)
            in sorted(device_usage.items())
        ]
        rows.append({"node": node, "ok": True, "devices": devices})

    return RunResult(
        feature=request.feature, ok=bool(rows) and all_ok,
        data={"rows": rows}, targets=list(results), errors=errors)


def npu_resource_check(args) -> int:
    run_log = RunLog(args, "npu_resource_check")
    run_log.info("开始NPU资源状态检查")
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
        if not row.get("ok"):
            run_log.fail(f"[{row['node']}] {row.get('error') or '检查失败'}")
            if row.get("raw_head"):
                run_log.info("未解析到NPU设备信息")
                run_log.info("原始输出:")
                for line in row["raw_head"]:
                    run_log.info(f"  {line}")
            continue
        run_log.info(f"节点：{row['node']}")
        run_log.info("NPU Resource Status:")
        for device in row["devices"]:
            hbm_used_mb = device["hbm_used_mb"]
            hbm_total_mb = device["hbm_total_mb"]
            run_log.info(
                f"  NPU {device['device_id']}: "
                f"HBM-Usage={hbm_used_mb}/{hbm_total_mb} MB "
                f"({hbm_used_mb / 1024.0:.2f}/{hbm_total_mb / 1024.0:.2f} GB), "
                f"Hugepages-Usage={device['hugepages_used']}/{device['hugepages_total']} pages"
            )

    if result.ok:
        run_log.ok("NPU资源状态检查完成")
    run_log.finish_log_dir()
    return 0 if result.ok else 1


def parse_npu_smi_output(output: str) -> Dict[int, Tuple[int, int, int, int]]:
    device_usage = {}
    lines = output.splitlines()
    
    i = 0
    while i < len(lines):
        line = lines[i].strip()
        
        match = re.match(r'^\|\s*(\d+)\s*\|', line)
        if match:
            device_id = int(match.group(1))
            
            hugepages = _extract_last_ratio(line)
            
            hbm = None
            if i + 1 < len(lines):
                next_line = lines[i + 1]
                if re.match(r'^\|\s*\|', next_line):
                    hbm = _extract_last_ratio(next_line)
                    i += 1
            
            if hbm is not None and hugepages is not None:
                device_usage[device_id] = (hbm[0], hbm[1], hugepages[0], hugepages[1])
        
        i += 1
    
    return device_usage


def _extract_last_ratio(line: str) -> Optional[Tuple[int, int]]:
    parts = line.split('|')
    last_field = ""
    for part in reversed(parts):
        stripped = part.strip()
        if stripped:
            last_field = stripped
            break
    
    if not last_field:
        return None
    
    matches = re.findall(r'(\d+)\s*/\s*(\d+)', last_field)
    if matches:
        used, total = matches[-1]
        return (int(used), int(total))
    
    return None
