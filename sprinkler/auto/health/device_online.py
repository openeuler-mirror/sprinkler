"""
设备上线状态检查功能
功能: 检查设备上线情况和上线顺序
支持设备号在 0-71 范围内的任意连续区间
"""

import os
import re
import shlex

from sprinkler.base.log import RunLog
from sprinkler.cli_adapter import request_from_args
from sprinkler.execution import (
    RunResult,
    execute_commands,
    register_feature,
    run_feature,
)

MIN_DEVICE_ID = 0
MAX_DEVICE_ID = 71
DEFAULT_EXPECTED_COUNT = 8
DEFAULT_NAMESPACE_NODE_PATH = "/proc/uda/namespace_node"

DAVINCI_ID_PATTERN = re.compile(r"davinci(\d+)")
NAMESPACE_DEVICE_LINE_PATTERN = re.compile(r"\s*(\d+)\s+(\d+)")
DAVINCI_LIST_COMMAND = "ls -1 /dev | grep -E '^davinci[0-9]+$' || true"


def parse_davinci_ids(text: str) -> list[int]:
    ids = []
    for line in str(text or "").splitlines():
        name = line.strip().rsplit("/", 1)[-1]
        match = DAVINCI_ID_PATTERN.fullmatch(name)
        if match:
            ids.append(int(match.group(1)))
    return sorted(ids)


def parse_namespace_node(content: str) -> list[int]:
    """解析 namespace_node，提取第一个 namespace 分组的设备 ID 列表。"""
    device_ids = []
    for line in str(content or "").splitlines():
        match = NAMESPACE_DEVICE_LINE_PATTERN.match(line)
        if match:
            device_ids.append(int(match.group(2)))
        elif device_ids:
            break
    return device_ids


def _validate_sequence(device_ids: list[int]) -> bool:
    if not device_ids:
        return False
    for index, device_id in enumerate(device_ids):
        if not MIN_DEVICE_ID <= device_id <= MAX_DEVICE_ID:
            return False
        if index > 0 and device_id != device_ids[index - 1] + 1:
            return False
    return True


def _node_label(target) -> str:
    return str(getattr(target, "name", "") or getattr(target, "host", "") or "target")


def _request_from_args(args):
    return request_from_args(args, "device_online", options={
        "expected_count": os.getenv("EXPECTED_COUNT", str(DEFAULT_EXPECTED_COUNT)),
        "namespace_node_path": os.getenv("NAMESPACE_NODE_PATH", DEFAULT_NAMESPACE_NODE_PATH),
    })


@register_feature(
    "device_online", target_type="cpu_os",
    option_names=("expected_count", "namespace_node_path"))
def _run_request(request, run_log=None):
    options = request.options
    try:
        expected_count = int(options.get("expected_count", DEFAULT_EXPECTED_COUNT))
    except (TypeError, ValueError):
        return RunResult(
            feature=request.feature, ok=False,
            errors=[f"expected_count 无效: {options.get('expected_count')!r}"])
    namespace_path = str(options.get("namespace_node_path") or DEFAULT_NAMESPACE_NODE_PATH)
    commands = [DAVINCI_LIST_COMMAND, f"cat {shlex.quote(namespace_path)}"]
    try:
        results = execute_commands(request, commands, run_log=run_log) or []
    except Exception as exc:
        return RunResult(feature=request.feature, ok=False, errors=[str(exc)])
    if len(results) != len(request.targets) * len(commands):
        return RunResult(
            feature=request.feature, ok=False,
            errors=[f"执行结果数量异常: 期望 {len(request.targets) * len(commands)}，"
                    f"实际 {len(results)}"])

    rows = []
    errors = []
    all_ok = True
    for index, target in enumerate(request.targets):
        node = _node_label(target)
        davinci_result = results[index * len(commands)]
        namespace_result = results[index * len(commands) + 1]
        messages = []
        device_ids = parse_davinci_ids(davinci_result.get("stdout") or "")
        count_ok = False
        namespace_ids = []
        sequence_ok = False
        namespace_content = str(namespace_result.get("stdout") or "")

        if not davinci_result.get("ok"):
            message = str(davinci_result.get("stderr") or davinci_result.get("stdout") or
                          davinci_result.get("error_type") or "执行失败").strip()
            messages.append({"level": "FAIL", "text": f"获取 /dev/davinci* 失败: {message}"})
        elif len(device_ids) != expected_count:
            messages.append({
                "level": "FAIL",
                "text": f"当前仅上线 {len(device_ids)} 张卡 (期望: {expected_count})",
            })
            messages.append({"level": "FAIL", "text": "存在设备上线问题，请检查环境"})
        else:
            invalid = [value for value in device_ids
                       if not MIN_DEVICE_ID <= value <= MAX_DEVICE_ID]
            if invalid:
                messages.append({
                    "level": "FAIL",
                    "text": f"存在超出合法范围({MIN_DEVICE_ID}-{MAX_DEVICE_ID})"
                            f"的davinci设备号: {sorted(invalid)}",
                })
            else:
                count_ok = True
                messages.append({
                    "level": "INFO",
                    "text": f"已成功上线 {len(device_ids)} 张卡, "
                            f"设备号范围: {min(device_ids)}-{max(device_ids)}",
                })

        if count_ok:
            if not namespace_result.get("ok"):
                message = str(namespace_result.get("stderr") or namespace_result.get("stdout") or
                              namespace_result.get("error_type") or "读取失败").strip()
                messages.append({
                    "level": "FAIL",
                    "text": f"无法读取 {namespace_path}: {message}",
                })
            else:
                namespace_ids = parse_namespace_node(namespace_content)
                if len(namespace_ids) != expected_count:
                    messages.append({
                        "level": "FAIL",
                        "text": f"设备ID数量异常: 期望{expected_count}, 实际{len(namespace_ids)}",
                    })
                    messages.append({
                        "level": "FAIL",
                        "text": "namespace_node 设备数量与期望不符，请检查环境",
                    })
                elif not _validate_sequence(namespace_ids):
                    messages.append({"level": "FAIL", "text": "设备上线顺序异常:"})
                    messages.append({
                        "level": "FAIL",
                        "text": "设备上线顺序存在问题，请检查环境",
                    })
                else:
                    sequence_ok = True
                    messages.append({
                        "level": "INFO",
                        "text": f"设备上线顺序正常，连续区间: "
                                f"{namespace_ids[0]}-{namespace_ids[-1]}",
                    })

        row_ok = count_ok and sequence_ok
        all_ok = all_ok and row_ok
        errors.extend(f"[{node}] {message['text']}" for message in messages
                      if message["level"] == "FAIL")
        rows.append({
            "node": node,
            "ok": row_ok,
            "expected_count": expected_count,
            "device_ids": device_ids,
            "count_ok": count_ok,
            "sequence_checked": count_ok,
            "sequence_ok": sequence_ok,
            "namespace_ids": namespace_ids,
            "namespace_path": namespace_path,
            "namespace_content": namespace_content if namespace_ids or not namespace_result.get("ok") else "",
            "messages": messages,
        })

    return RunResult(
        feature=request.feature, ok=bool(rows) and all_ok,
        data={"rows": rows}, targets=list(results), errors=errors)


def device_online_check(args) -> int:
    log = RunLog(args, "device_online")
    print(f"日志目录: {log.path}")
    try:
        request = _request_from_args(args)
    except Exception as exc:
        log.fail(str(exc))
        log.finish_log_dir()
        return 1

    expected = request.options.get("expected_count", DEFAULT_EXPECTED_COUNT)
    log.info("=" * 40)
    log.info("开始设备上线状态检查")
    log.info(f"期望设备数量: {expected}")
    log.info(
        f"设备号区间不固定（合法范围: {MIN_DEVICE_ID}-{MAX_DEVICE_ID}，连续递增即可）")

    result = run_feature(request, run_log=log)
    rows = (result.data or {}).get("rows") or []
    if not rows:
        log.fail("; ".join(result.errors) or "执行失败")
        log.finish_log_dir()
        return 1

    for row in rows:
        if len(rows) > 1:
            log.info(f"节点：{row['node']}")
        for message in row.get("messages") or []:
            if message["level"] == "FAIL":
                log.fail(message["text"])
            else:
                log.info(message["text"])
        if row.get("namespace_content"):
            for line in str(row["namespace_content"]).splitlines():
                log.info(line)
    if result.ok:
        log.info("设备上线状态检查通过，环境正常")
    log.finish_log_dir()
    return 0 if result.ok else 1
