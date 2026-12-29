"""PTA 单机算子测试，支持本地/远程 CPU OS 目标与 MCP 调用。"""

import base64
import shlex

from sprinkler.base.log import RunLog
from sprinkler.base.ranges import parse_range
from sprinkler.cli_adapter import option_passed, request_from_args
from sprinkler.execution import (
    RunResult,
    execute_commands,
    register_feature,
    run_feature,
)
from sprinkler.utils.env_setup import DEFAULT_CANN_PATH, conda_activate_lines

from .pta_cluster.pta_common import (
    OutputParser,
    RankResult,
    TEST_SCRIPT_MAP,
    VALID_TEST_TYPES,
    fail_and_finish,
    format_gpt_table,
    parse_gpt_results,
    resolve_test_script,
    validate_results_text,
)

FEATURE_NAME = "pta_test"
CHECK_ID = "pta_test"
OPTION_NAMES = ("op_type", "rank", "nproc_per_node", "master_port", "conda_env", "cann_path")
DEFAULT_OP_TYPE = "alltoall"
DEFAULT_MASTER_PORT = 20022
DEFAULT_TIMEOUT = 60
DEFAULT_CLI_RANK = "0-7"

ERROR_MARK = "__SPRINKLER_PTA_ERROR__"
NPROC_MARK = "__SPRINKLER_PTA_NPROC__"
MASTER_ADDR_MARK = "__SPRINKLER_PTA_MASTER_ADDR__"
CANN_ACTIVE_MARK = "__SPRINKLER_PTA_CANN_ACTIVE__"
OUTPUT_BEGIN_MARK = "__SPRINKLER_PTA_BEGIN__"
OUTPUT_END_MARK = "__SPRINKLER_PTA_END__"


def _int_option(options, name, default, label, minimum=None, maximum=None):
    value = options.get(name, default)
    if isinstance(value, bool):
        raise ValueError(f"{label} 无效: {value!r}")
    if isinstance(value, float) and not value.is_integer():
        raise ValueError(f"{label} 无效: {value!r}")
    try:
        number = int(value)
    except (TypeError, ValueError):
        raise ValueError(f"{label} 无效: {value!r}") from None
    if minimum is not None and number < minimum:
        raise ValueError(f"{label} 不能小于 {minimum}: {number}")
    if maximum is not None and number > maximum:
        raise ValueError(f"{label} 不能大于 {maximum}: {number}")
    return number


def _parse_request_options(options):
    unknown = sorted(set(options) - set(OPTION_NAMES))
    if unknown:
        raise ValueError(f"unknown options: {', '.join(unknown)}")
    op_type = str(options.get("op_type") or DEFAULT_OP_TYPE).strip().lower()
    if op_type not in VALID_TEST_TYPES:
        raise ValueError(f"不支持的测试类型: {op_type} (支持: {', '.join(VALID_TEST_TYPES)})")
    nproc_per_node = _int_option(options, "nproc_per_node", 0, "nproc_per_node", minimum=0)
    master_port = _int_option(
        options, "master_port", DEFAULT_MASTER_PORT, "master_port", minimum=1, maximum=65535)
    rank_value = options.get("rank")
    rank_list = ""
    if rank_value not in (None, ""):
        if not isinstance(rank_value, str):
            raise ValueError(f"rank 参数无效: {rank_value!r}")
        raw_rank = rank_value.strip()
        try:
            ranks = parse_range(raw_rank)
        except ValueError as exc:
            raise ValueError(f"rank 参数无效: {raw_rank}") from exc
        if not ranks or any(rank < 0 for rank in ranks):
            raise ValueError(f"rank 参数无效: {raw_rank}")
        rank_list = ",".join(str(rank) for rank in ranks)
        nproc_per_node = len(ranks)
    conda_env = str(options.get("conda_env") or "").strip()
    if "cann_path" in options:
        cann_path = str(options.get("cann_path") or "").strip()
        if not cann_path:
            raise ValueError("cann_path 不能为空")
    else:
        cann_path = DEFAULT_CANN_PATH
    return {
        "op_type": op_type,
        "script_name": TEST_SCRIPT_MAP[op_type],
        "nproc_per_node": nproc_per_node,
        "master_port": master_port,
        "rank_list": rank_list,
        "conda_env": conda_env,
        "cann_path": cann_path,
        "cann_required": cann_path != DEFAULT_CANN_PATH,
    }


def _build_target_command(settings, script_b64, timeout):
    lines = ["set -e"]
    if settings["conda_env"]:
        lines += conda_activate_lines(settings["conda_env"])
    else:
        lines += [
            "if command -v python3 >/dev/null 2>&1; then python_exe=python3",
            "elif command -v python >/dev/null 2>&1; then python_exe=python",
            f'else echo "{ERROR_MARK} 未找到 python3/python"; exit 2; fi',
        ]
    lines += [
        f"CANN_PATH={shlex.quote(settings['cann_path'])}",
        'case "$CANN_PATH" in "~/"*) CANN_PATH="$HOME/${CANN_PATH#\\~/}";; esac',
        'if [ -f "$CANN_PATH" ]; then',
        "  set +e",
        '  . "$CANN_PATH" >/dev/null 2>&1 || true',
        "  set -e",
        f'  echo "{CANN_ACTIVE_MARK} 1"',
        "else",
        f'  echo "{CANN_ACTIVE_MARK} 0"',
    ]
    if settings["cann_required"]:
        lines += [f'  echo "{ERROR_MARK} CANN set_env 文件不存在: $CANN_PATH"', "  exit 2"]
    lines.append("fi")
    if settings["nproc_per_node"] > 0:
        lines.append(f"NPROC={settings['nproc_per_node']}")
    else:
        lines += [
            'NPROC=$("$python_exe" -c "import torch, torch_npu; print(torch.npu.device_count())" 2>/dev/null || true)',
            'case "$NPROC" in ""|*[!0-9]*) NPROC=0;; esac',
            f'if [ "$NPROC" -le 0 ]; then echo "{ERROR_MARK} 未检测到NPU设备"; exit 2; fi',
        ]
    script_name = settings["script_name"]
    lines += [
        'MASTER_ADDR=$("$python_exe" -c "import socket; s=socket.socket(socket.AF_INET, socket.SOCK_DGRAM); s.connect((\'8.8.8.8\', 80)); print(s.getsockname()[0]); s.close()" 2>/dev/null || true)',
        'case "$MASTER_ADDR" in ""|*[!0-9.]*) MASTER_ADDR=127.0.0.1;; esac',
        f'echo "{NPROC_MARK} $NPROC"',
        f'echo "{MASTER_ADDR_MARK} $MASTER_ADDR"',
        f'TMP=$(mktemp -d) || {{ echo "{ERROR_MARK} 创建临时目录失败"; exit 2; }}',
        "trap 'rm -rf \"$TMP\"' EXIT",
        f"printf '%s' {shlex.quote(script_b64)} | \"$python_exe\" -c 'import base64,sys; sys.stdout.buffer.write(base64.b64decode(sys.stdin.buffer.read()))' > \"$TMP/{script_name}\" || {{ echo \"{ERROR_MARK} 写入测试脚本失败\"; exit 2; }}",
        f'echo "{OUTPUT_BEGIN_MARK}"',
        "set +e",
        "if command -v timeout >/dev/null 2>&1; then",
    ]
    runner = (
        f'"$python_exe" -m torch.distributed.run --master_addr="$MASTER_ADDR" '
        f"--master_port={settings['master_port']} --nnodes=1 --node_rank=0 "
        f'--nproc_per_node="$NPROC" "$TMP/{script_name}"'
    )
    rank_part = f" --rank {shlex.quote(settings['rank_list'])}" if settings["rank_list"] else ""
    lines += [
        f"  timeout -k 5 {int(timeout)} {runner}{rank_part} 2>&1",
        "else",
        f"  {runner}{rank_part} 2>&1",
        "fi",
        "rc=$?",
        "set -e",
        'echo ""',
        f'echo "{OUTPUT_END_MARK} $rc"',
        "exit $rc",
    ]
    return "bash -c " + shlex.quote("\n".join(lines) + "\n")


def _last_line(text):
    lines = [line.strip() for line in str(text or "").splitlines() if line.strip()]
    return lines[-1] if lines else ""


def _with_detail(reason, text):
    detail = _last_line(text)
    return f"{reason}: {detail}" if detail else reason


def _is_port_conflict(text):
    lowered = str(text or "").lower()
    return "address already in use" in lowered or "eaddrinuse" in lowered


def _fill_node_results(node, test_type, output_text):
    if test_type == "gpt":
        rows = parse_gpt_results(output_text)
        node["gpt_results"] = sorted(rows, key=lambda row: row["device"])
        return
    parser = OutputParser()
    rank_result = RankResult()
    lines = []
    for line in output_text.splitlines():
        summary = parser.parse_line(line, test_type, rank_result)
        if summary:
            lines.append(summary)
    node["result_lines"] = lines


def _parse_target_result(label, target, result, settings, timeout):
    result = result or {}
    stdout = str(result.get("stdout") or "").replace("\r", "")
    stderr = str(result.get("stderr") or "")
    meta = {"nproc": None, "master_addr": "", "cann_active": False, "error": "", "rc": None}
    output_lines = []
    in_output = False
    markers_seen = False
    for line in stdout.splitlines():
        text = line.strip()
        if text.startswith(ERROR_MARK):
            markers_seen = True
            meta["error"] = text[len(ERROR_MARK):].strip()
        elif text.startswith(NPROC_MARK):
            markers_seen = True
            value = text[len(NPROC_MARK):].strip()
            if value.isdigit():
                meta["nproc"] = int(value)
        elif text.startswith(MASTER_ADDR_MARK):
            markers_seen = True
            meta["master_addr"] = text[len(MASTER_ADDR_MARK):].strip()
        elif text.startswith(CANN_ACTIVE_MARK):
            markers_seen = True
            meta["cann_active"] = text[len(CANN_ACTIVE_MARK):].strip() == "1"
        elif text == OUTPUT_BEGIN_MARK:
            markers_seen = True
            in_output = True
        elif text.startswith(OUTPUT_END_MARK):
            markers_seen = True
            in_output = False
            tail = text[len(OUTPUT_END_MARK):].strip()
            if tail.lstrip("-").isdigit():
                meta["rc"] = int(tail)
        elif in_output:
            output_lines.append(line)

    output_text = "\n".join(output_lines) if markers_seen else ""
    if not markers_seen and result.get("ok"):
        output_text = stdout
        meta["rc"] = int(result.get("rc", 0))
    nproc = meta["nproc"] or settings["nproc_per_node"] or None
    node = {
        **settings,
        "node": label,
        "host": str(getattr(target, "host", "") or ""),
        "ok": False,
        "test_type": settings["op_type"],
        "nproc": nproc,
        "master_addr": meta["master_addr"],
        "timeout": int(timeout),
        "cann_active": meta["cann_active"],
        "exit_code": meta["rc"],
        "reason": "",
        "gpt_results": [],
        "result_lines": [],
        "detail_lines": [],
    }
    error_type = str(result.get("error_type") or "")
    if meta["error"]:
        node["reason"] = meta["error"]
    elif meta["rc"] is None and not result.get("ok"):
        detail = _last_line(stderr) or _last_line(stdout)
        if error_type == "timeout" or "timed out" in detail.lower():
            node["reason"] = _with_detail(f"测试超时 ({timeout}s)", output_text)
        else:
            node["reason"] = detail or error_type or "执行失败"
    else:
        rc = meta["rc"] if meta["rc"] is not None else int(result.get("rc", 255))
        node["exit_code"] = rc
        if rc != 0:
            if _is_port_conflict(output_text):
                node["reason"] = f"测试失败 (master_port {settings['master_port']} 已被占用)"
            elif rc == 124:
                node["reason"] = _with_detail(f"测试超时 ({timeout}s)", output_text)
            else:
                node["reason"] = _with_detail(f"测试失败 (退出码: {rc})", output_text)
        else:
            reason = validate_results_text(settings["op_type"], output_text, nproc or 0)
            if reason:
                node["reason"] = f"验证失败: {reason}"
            else:
                node["ok"] = True
            _fill_node_results(node, settings["op_type"], output_text)
    if not node["ok"]:
        detail_source = output_text if output_text.strip() else (stderr or stdout)
        node["detail_lines"] = [
            line.rstrip() for line in detail_source.splitlines() if line.strip()
        ][-5:]
    return node


@register_feature(FEATURE_NAME, target_type="cpu_os", option_names=OPTION_NAMES,
                  default_timeout=DEFAULT_TIMEOUT)
def _run_request(request, run_log=None):
    try:
        settings = _parse_request_options(request.options)
        for target in request.targets:
            kind = str((target.meta or {}).get("kind") or "")
            if kind and kind != "cpu_os":
                raise ValueError(f"pta_test 仅支持 cpu_os 目标: {target.label()} ({kind})")
        script_path = resolve_test_script(settings["op_type"])
        script_b64 = base64.b64encode(
            script_path.read_text(encoding="utf-8").encode("utf-8")).decode("ascii")
    except (ValueError, FileNotFoundError, OSError) as exc:
        return RunResult(feature=request.feature, ok=False, errors=[str(exc)])

    command = _build_target_command(settings, script_b64, request.timeout)
    try:
        results = execute_commands(request, [command], run_log=run_log) or []
    except Exception as exc:
        return RunResult(feature=request.feature, ok=False,
                         errors=[f"PTA 执行失败: {exc}"])
    if len(results) != len(request.targets):
        return RunResult(
            feature=request.feature, ok=False,
            errors=[f"执行结果数量异常: 期望 {len(request.targets)}，实际 {len(results)}"])

    nodes = []
    errors = []
    target_summaries = []
    for target, result in zip(request.targets, results):
        label = str(getattr(target, "name", "") or getattr(target, "host", "target") or "target")
        node = _parse_target_result(label, target, result, settings, request.timeout)
        nodes.append(node)
        target_summaries.append(
            {key: value for key, value in (result or {}).items() if key != "cmd"})
        if not node["ok"]:
            errors.append(f"[{label}] {node['reason']}")
    passed = sum(1 for node in nodes if node["ok"])
    return RunResult(
        feature=request.feature,
        ok=bool(nodes) and passed == len(nodes),
        data={"nodes": nodes, "passed": passed, "total": len(nodes)},
        targets=target_summaries,
        errors=errors,
    )


def _request_options_from_args(args):
    options = {}
    op_type = str(getattr(args, "op_type", "") or DEFAULT_OP_TYPE).strip()
    if option_passed("-op-type", "-op_type") or op_type != DEFAULT_OP_TYPE:
        options["op_type"] = op_type
    rank = str(getattr(args, "rank", "") or "").strip()
    if option_passed("-rank") or (rank and rank != DEFAULT_CLI_RANK):
        options["rank"] = rank
    nproc = getattr(args, "nproc_per_node", 0)
    if option_passed("-nproc-per-node", "-nproc_per_node") or nproc not in (0, None):
        options["nproc_per_node"] = nproc
    master_port = getattr(args, "master_port", DEFAULT_MASTER_PORT)
    if option_passed("-master-port", "-master_port") or master_port != DEFAULT_MASTER_PORT:
        options["master_port"] = master_port
    conda_env = str(getattr(args, "conda_env", "") or "").strip()
    if conda_env:
        options["conda_env"] = conda_env
    cann_path = str(getattr(args, "cann_path", DEFAULT_CANN_PATH) or "").strip()
    if option_passed("-cann-path", "-cann_path") or cann_path != DEFAULT_CANN_PATH:
        options["cann_path"] = cann_path
    return options


def _request_from_args(args):
    return request_from_args(args, FEATURE_NAME, options=_request_options_from_args(args))


def _display_command(node):
    python_bin = "python" if node.get("conda_env") else "python3"
    nproc = node["nproc"] if node.get("nproc") is not None else "<auto>"
    master_addr = node.get("master_addr") or "<auto>"
    parts = [
        f"--master_addr={master_addr}",
        f"--master_port={node['master_port']}",
        "--nnodes=1",
        "--node_rank=0",
        f"--nproc_per_node={nproc}",
        node.get("script_name", ""),
    ]
    if node.get("rank_list"):
        parts.extend(["--rank", node["rank_list"]])
    return f"{python_bin} -m torch.distributed.run " + " ".join(parts)


def _display_node(log, node, node_count):
    if node_count > 1:
        log.info(f"节点：{node['node']}")
    nproc = node["nproc"] if node.get("nproc") is not None else "-"
    log.info("=" * 38)
    log.info("PTA测试配置")
    log.info("=" * 38)
    log.info(f"测试类型:   {node['test_type']}")
    log.info("节点数量:   1")
    log.info(f"总进程数:   {nproc}")
    log.info(f"主节点:     {node.get('master_addr') or '-'}:{node['master_port']}")
    log.info(f"超时时间:   {node['timeout']}s")
    log.info("-" * 38)
    log.info(f"  [主节点] (进程数{nproc}):")
    env_display = node["cann_path"] if node.get("cann_active") else "(无)"
    log.info(f"    ENV: {env_display}")
    if node.get("conda_env"):
        log.info(f"    CONDA: {node['conda_env']}")
    log.info(f"    CMD: {_display_command(node)}")
    if not node["ok"]:
        for line in node.get("detail_lines") or []:
            log.info(f"    {line}")
        log.fail(node.get("reason") or "执行失败")
        return
    if node["test_type"] == "gpt":
        log.info("=" * 38)
        log.info("GPT测试结果 (按设备ID排序)")
        rows = node.get("gpt_results") or []
        if not rows:
            log.info("  未检测到GPT测试结果")
        else:
            for line in format_gpt_table(rows):
                log.info(line)
    else:
        lines = node.get("result_lines") or []
        if lines:
            log.info("=" * 38)
            log.info(f"PTA测试结果 ({node['test_type']})")
            for line in lines:
                log.info(line)


def execute(args) -> int:
    log = RunLog(args, CHECK_ID)
    log.info(f"日志目录: {log.path}")
    try:
        request = _request_from_args(args)
    except Exception as exc:
        log.fail(str(exc))
        return fail_and_finish(log)
    result = run_feature(request, run_log=log)
    nodes = (result.data or {}).get("nodes") or []
    if not nodes:
        log.fail("; ".join(result.errors) or "执行失败")
        return fail_and_finish(log)
    passed = 0
    for node in nodes:
        _display_node(log, node, len(nodes))
        if node.get("ok"):
            passed += 1
    log.auto_details(log.check_id, passed, len(nodes))
    log.finish_log_dir()
    return 0 if result.ok else 1


def pta_test_check(args) -> int:
    return execute(args)
