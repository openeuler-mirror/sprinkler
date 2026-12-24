"""FLOPS 检测：加载 Ascend 环境后，对每张 NPU 执行 ascend-dmi 算力测试。

支持本机与远端两种模式：
- 未指定目标参数：在本机执行；
- 指定 ``-node`` / ``-ip`` / ``-xlsx`` / ``-sp`` / ``-ca`` 时：通过 SSH 在远端
  节点执行，按目标输入顺序输出每个节点的结果。

流程：
1. source 三个 Ascend 环境脚本（可经 ``-driver-path`` / ``-cann-path`` / ``-dmi-path``
   覆盖），校验 ``ascend-dmi``；
2. 通过 /dev/davinci* 探测 NPU 卡，并按显式 ``-rank`` 选择待测卡
   （未指定时使用全部卡，与 device_online 一致）；
3. 并发执行 ``ascend-dmi -f -t <type> -d <cardID> -q``（``-dmi-type`` 可配，
   默认 ``mxfp4``）；
4. 解析表格结果（算力列标题从表头提取），按节点/卡号顺序用统一格式打印。
"""

import math
import re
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

CHECK_ID = "flops"

DRIVER_ENV = "/usr/local/Ascend/driver/bin/setenv.bash"
DEFAULT_CANN_ENV = "/usr/local/Ascend/ascend-toolkit/latest/set_env.sh"
TOOLBOX_ENV = "/usr/local/Ascend/toolbox/set_env.sh"

DMI_TYPES = (
    "hif4", "hif8", "hf32", "mxfp4", "fp8",
    "bf16", "int8", "mxfp8", "fp16", "fp32",
)

FLOPS_OPTION_NAMES = (
    "dmi_type", "rank", "target", "driver_path", "cann_path", "dmi_path",
)

DMI_HEADER_RE = re.compile(r"\bDevice\b.*\bDuration\b.*\bPower\b", re.IGNORECASE)
DMI_COMPUTE_LABEL_RE = re.compile(r"\S+@\S+")
DMI_SEPARATOR_RE = re.compile(r"^\s*-{3,}\s*$")
DMI_NUMBER_RE = re.compile(r"^[+-]?[\d,]+(?:\.\d+)?$")

DMI_COLUMNS = (
    ("device", "Device"),
    ("execute_times", "Execute Times"),
    ("duration_ms", "Duration(ms)"),
    ("compute", "Compute"),
    ("power", "Power(W)"),
)

DMI_TIMEOUT = 600

WARN_POWER = 6553.5

REMOTE_ERROR = "__SPRINKLER_DMI_ERROR__"
REMOTE_NOTE = "__SPRINKLER_DMI_NOTE__"
REMOTE_CARDS = "__SPRINKLER_DMI_CARDS__"
REMOTE_SELECTED = "__SPRINKLER_DMI_SELECTED__"
REMOTE_SKIPPED = "__SPRINKLER_DMI_SKIPPED__"
REMOTE_BEGIN = "__SPRINKLER_DMI_BEGIN__"
REMOTE_STDERR = "__SPRINKLER_DMI_STDERR__"
REMOTE_END = "__SPRINKLER_DMI_END__"


def _parse_dmi_output(text):
    """解析 ascend-dmi 表格：Device / Execute Times / Duration(ms) / 算力 / Power(W)。

    不依赖列宽或分隔线长度：先定位表头并从表头提取算力列标题（如
    ``TFLOPS@FP32`` / ``TOPS@INT8``），再按空白分词校验 5 个字段。
    返回 ``(rows, reason, compute_label)``。
    """
    content = str(text or "").replace("\r", "")
    rows, rejects, header_seen, compute_label = [], [], False, ""
    for raw in content.splitlines():
        line = raw.strip()
        if not line:
            continue
        if DMI_HEADER_RE.search(line):
            header_seen = True
            match = DMI_COMPUTE_LABEL_RE.search(line)
            if match and not compute_label:
                compute_label = match.group(0)
            continue
        if DMI_SEPARATOR_RE.match(line) or not header_seen:
            continue
        parts = line.split()
        if not parts[0].isdigit():
            continue
        if len(parts) != len(DMI_COLUMNS):
            rejects.append((line, f"应为 {len(DMI_COLUMNS)} 列，实际 {len(parts)} 列"))
            continue
        bad_tokens = [token for token in parts[1:] if not DMI_NUMBER_RE.match(token)]
        if bad_tokens:
            rejects.append((line, f"字段非法: {', '.join(bad_tokens)}"))
            continue
        rows.append({"device": int(parts[0]), "execute_times": parts[1],
                     "duration_ms": parts[2], "compute": parts[3], "power": parts[4]})
    if rows:
        return rows, "", compute_label
    if not content.strip():
        return rows, "无输出", compute_label
    if not header_seen:
        return rows, "未找到 DMI 表头（输出格式可能不符）", compute_label
    if rejects:
        line, reason = rejects[0]
        return rows, f"表头后存在无法解析的数据行（{reason}）: {line}", compute_label
    return rows, "已找到表头但无数据行", compute_label


def _value_as_float(value):
    try:
        return float(str(value or "").replace(",", "").strip())
    except (TypeError, ValueError):
        return None


def _row_level(row, compute_target=None):
    """功耗命中 6553.5，或算力严格低于 -target 时，该行用 WARN 级别打印。"""
    power = _value_as_float(row.get("power"))
    if power is not None and power == WARN_POWER:
        return "WARN"

    if compute_target is not None:
        compute = _value_as_float(row.get("compute"))
        if compute is not None and compute < compute_target:
            return "WARN"
    return "INFO"


def _format_dmi_table(rows, compute_label="Compute", compute_target=None):
    """把解析结果按固定 5 列对齐，返回 ``(级别, 行)`` 列表。"""
    headers = [label for _, label in DMI_COLUMNS]
    headers[3] = compute_label or "Compute"
    values = [[str(row[key]) for key, _ in DMI_COLUMNS] for row in rows]
    widths = [max([len(headers[index])] + [len(row[index]) for row in values])
              for index in range(len(headers))]
    border = "+-" + "-+-".join("-" * width for width in widths) + "-+"

    def line(cells):
        return "| " + " | ".join(cell.ljust(widths[index])
                                 for index, cell in enumerate(cells)) + " |"

    entries = [("INFO", border), ("INFO", line(headers)), ("INFO", border)]
    entries.extend((_row_level(row, compute_target), line(cells))
                   for row, cells in zip(rows, values))
    entries.append(("INFO", border))
    return entries


def _build_remote_script(driver_env, driver_explicit, cann_env, cann_explicit,
                         dmi_env, dmi_explicit, dmi_type, requested_ranks, card_timeout):
    lines = [
        f"DRIVER_ENV={shlex.quote(driver_env)}",
        f"DRIVER_REQUIRED={1 if driver_explicit else 0}",
        f"CANN_ENV={shlex.quote(cann_env)}",
        f"CANN_REQUIRED={1 if cann_explicit else 0}",
        f"DMI_ENV={shlex.quote(dmi_env)}",
        f"DMI_REQUIRED={1 if dmi_explicit else 0}",
        f"DMI_TYPE={shlex.quote(dmi_type)}",
        f"RANK_LIST={shlex.quote(' '.join(str(r) for r in requested_ranks))}",
        f"CARD_TIMEOUT={int(card_timeout)}",
        r'''
if [ ! -f "$DMI_ENV" ]; then
  [ "$DMI_REQUIRED" = "1" ] && { echo "__SPRINKLER_DMI_ERROR__ DMI toolbox set_env 文件不存在: $DMI_ENV"; exit 1; }
  echo "__SPRINKLER_DMI_ERROR__ 未找到 $DMI_ENV，请先安装 ascend-dmi"; exit 1
fi
die() { echo "__SPRINKLER_DMI_ERROR__ $*"; exit 1; }
apply_env() {
  if [ -f "$1" ]; then source "$1" >/dev/null || die "加载环境变量失败: $1"
  elif [ "$2" = "1" ]; then die "$3 文件不存在: $1"
  else echo "__SPRINKLER_DMI_NOTE__ 环境脚本不存在，跳过: $1"; fi
}
apply_env "$DRIVER_ENV" "$DRIVER_REQUIRED" "driver setenv"
apply_env "$CANN_ENV" "$CANN_REQUIRED" "CANN set_env"
apply_env "$DMI_ENV" "1" "DMI toolbox set_env"
BIN=$(which ascend-dmi 2>/dev/null) || true
[ -n "$BIN" ] || die "未找到 ascend-dmi 可执行文件，请先安装 ascend-dmi"
[ -f "$BIN" ] || die "ascend-dmi 文件不存在: $BIN，请先安装 ascend-dmi"
[ -x "$BIN" ] || die "ascend-dmi 没有可执行权限: $BIN，请先安装 ascend-dmi"
echo "__SPRINKLER_DMI_NOTE__ ascend-dmi 路径: $BIN"
CARDS=""
for p in /dev/davinci[0-9]*; do
  [ -e "$p" ] || continue
  num=${p##*/davinci}
  case "$num" in ''|*[!0-9]*) continue;; esac
  CARDS="$CARDS $num"
done
CARDS=$(printf '%s\n' $CARDS | sort -n | tr '\n' ' ')
[ -n "$CARDS" ] || die "未在 /dev/davinci* 检测到可用 NPU 卡"
echo "__SPRINKLER_DMI_CARDS__ $CARDS"
if [ -n "$RANK_LIST" ]; then
  SELECTED=""; SKIPPED=""
  for r in $RANK_LIST; do
    case " $CARDS " in *" $r "*) SELECTED="$SELECTED $r";; *) SKIPPED="$SKIPPED $r";; esac
  done
  [ -n "$SKIPPED" ] && echo "__SPRINKLER_DMI_SKIPPED__ $SKIPPED"
  SELECTED=$(printf '%s\n' $SELECTED | sort -n | tr '\n' ' ')
  [ -n "$SELECTED" ] || die "-rank 指定的卡均不存在"
else
  SELECTED="$CARDS"
fi
echo "__SPRINKLER_DMI_SELECTED__ $SELECTED"
TMP=$(mktemp -d) || die "创建临时目录失败"
trap 'rm -rf "$TMP"' EXIT
TIMEOUT_CMD=""
command -v timeout >/dev/null 2>&1 && TIMEOUT_CMD="timeout $CARD_TIMEOUT"
for id in $SELECTED; do
  ( $TIMEOUT_CMD "$BIN" -f -t "$DMI_TYPE" -d "$id" -q >"$TMP/$id.out" 2>"$TMP/$id.err"; echo $? > "$TMP/$id.rc" ) &
done
wait
for id in $SELECTED; do
  rc=$(cat "$TMP/$id.rc" 2>/dev/null); [ -n "$rc" ] || rc=255
  echo "__SPRINKLER_DMI_BEGIN__ $id $rc"
  cat "$TMP/$id.out" 2>/dev/null; echo ""
  echo "__SPRINKLER_DMI_STDERR__"
  cat "$TMP/$id.err" 2>/dev/null; echo ""
  echo "__SPRINKLER_DMI_END__ $id"
done
''',
    ]
    return "\n".join(lines)


def _parse_int_list(text):
    return [int(token) for token in str(text or "").split() if token.isdigit()]


def _parse_remote_payload(text):
    lines = str(text or "").replace("\r", "").splitlines()
    payload = {
        "error": "", "notes": [], "cards": [],
        "selected": [], "skipped": [], "outcomes": [],
    }
    index = 0
    while index < len(lines):
        line = lines[index].strip()
        if line.startswith(REMOTE_ERROR):
            payload["error"] = line[len(REMOTE_ERROR):].strip()
        elif line.startswith(REMOTE_NOTE):
            payload["notes"].append(line[len(REMOTE_NOTE):].strip())
        elif line.startswith(REMOTE_CARDS):
            payload["cards"] = _parse_int_list(line[len(REMOTE_CARDS):])
        elif line.startswith(REMOTE_SELECTED):
            payload["selected"] = _parse_int_list(line[len(REMOTE_SELECTED):])
        elif line.startswith(REMOTE_SKIPPED):
            payload["skipped"] = _parse_int_list(line[len(REMOTE_SKIPPED):])
        elif line.startswith(REMOTE_BEGIN):
            parts = line[len(REMOTE_BEGIN):].split()
            if (len(parts) >= 2 and parts[0].isdigit()
                    and parts[1].lstrip("-").isdigit()):
                card_id = int(parts[0])
                card_rc = int(parts[1])
                index += 1
                stdout_lines = []
                while index < len(lines) and lines[index].strip() != REMOTE_STDERR:
                    stdout_lines.append(lines[index])
                    index += 1
                if index < len(lines) and lines[index].strip() == REMOTE_STDERR:
                    index += 1
                stderr_lines = []
                while (index < len(lines)
                       and not lines[index].strip().startswith(REMOTE_END)):
                    stderr_lines.append(lines[index])
                    index += 1
                payload["outcomes"].append((
                    card_id, card_rc,
                    "\n".join(stdout_lines),
                    "\n".join(stderr_lines),
                ))
        index += 1
    return payload


def _validate_dmi_type_option(value):
    value = str(value or "mxfp4").strip().lower()
    if value not in DMI_TYPES:
        raise ValueError(f"不支持的 DMI 算力类型: {value}（可选: {', '.join(DMI_TYPES)}）")
    return value


def _parse_rank_option(value):
    if value is None:
        return []
    spec = str(value or "").strip()
    try:
        ranks = parse_range(spec)
    except ValueError as exc:
        raise ValueError(f"-rank 参数无效: {spec} ({exc})") from exc
    if not ranks:
        raise ValueError("-rank 未指定任何 NPU 编号")
    return ranks


def _parse_threshold_option(value):
    try:
        threshold = float(value)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"-target 参数无效: {value}") from exc
    if not math.isfinite(threshold) or threshold <= 0:
        raise ValueError("-target 必须是大于 0 的有限数")
    return threshold


def _script_path_option(options, key, default, label):
    if key not in options:
        return default, False
    value = str(options.get(key) or "").strip()
    if not value:
        raise ValueError(f"{label} 路径为空")
    return value, True


def _card_result(card_id, returncode, stdout, stderr, error):
    """Return (rows, compute_label, ok, messages) without writing logs."""
    messages = []
    if returncode != 0 or error:
        detail = error
        if not detail:
            output_lines = stderr.strip().splitlines() or stdout.strip().splitlines()
            detail = output_lines[-1] if output_lines else "无输出"
        messages.append({"level": "FAIL",
                         "text": f"NPU Card {card_id} 执行失败 (rc={returncode}): {detail}"})
        if stdout.strip():
            messages.append({"level": "DETAIL",
                             "text": f"[card {card_id}] stdout:\n{stdout.rstrip()}"})
        if stderr.strip():
            messages.append({"level": "DETAIL",
                             "text": f"[card {card_id}] stderr:\n{stderr.rstrip()}"})
        return [], "", False, messages
    parsed, reason, label_text = _parse_dmi_output(stdout)
    if not parsed:
        messages.append({
            "level": "FAIL",
            "text": f"NPU Card {card_id} 执行成功但未解析到有效结果: {reason}",
        })
        messages.append({"level": "DETAIL",
                         "text": f"[card {card_id}] stdout:\n{stdout.rstrip()}"})
        return [], "", False, messages
    return parsed, label_text, True, messages


def _request_options_from_args(args):
    options = {"dmi_type": getattr(args, "dmi_type", "") or "mxfp4"}
    if option_passed("-rank"):
        options["rank"] = getattr(args, "rank", "")
    if option_passed("-target"):
        options["target"] = getattr(args, "target", None)
    for names, attr in (
            (("-driver-path", "-driver_path"), "driver_path"),
            (("-cann-path", "-cann_path"), "cann_path"),
            (("-dmi-path", "-dmi_path"), "dmi_path")):
        if option_passed(*names):
            options[attr] = getattr(args, attr, "")
    return options


def _request_from_args(args):
    return request_from_args(
        args, "flops", options=_request_options_from_args(args))


@register_feature("flops", target_type="cpu_os", option_names=FLOPS_OPTION_NAMES,
                  default_timeout=DMI_TIMEOUT + 60)
def _run_flops_request(request, run_log=None):
    options = request.options
    try:
        dmi_type = _validate_dmi_type_option(options.get("dmi_type"))
        requested_ranks = _parse_rank_option(options.get("rank"))
        compute_target = (
            _parse_threshold_option(options["target"]) if "target" in options else None)
        driver_env, driver_explicit = _script_path_option(
            options, "driver_path", DRIVER_ENV, "driver setenv")
        cann_env, cann_explicit = _script_path_option(
            options, "cann_path", DEFAULT_CANN_ENV, "CANN set_env")
        dmi_env, dmi_explicit = _script_path_option(
            options, "dmi_path", TOOLBOX_ENV, "DMI toolbox set_env")
    except ValueError as exc:
        return RunResult(feature=request.feature, ok=False, errors=[str(exc)])

    script = _build_remote_script(
        driver_env, driver_explicit, cann_env, cann_explicit,
        dmi_env, dmi_explicit, dmi_type, requested_ranks, DMI_TIMEOUT)
    command = "bash -c " + shlex.quote(script)
    try:
        results = execute_commands(request, [command], run_log=run_log) or []
    except Exception as exc:
        return RunResult(feature=request.feature, ok=False,
                         errors=[f"FLOPS 执行失败: {exc}"])
    if len(results) != len(request.targets):
        return RunResult(
            feature=request.feature, ok=False,
            errors=[f"执行结果数量异常: 期望 {len(request.targets)}，实际 {len(results)}"])

    all_rows = []
    nodes = []
    passed = 0
    total = 0
    failed = False
    for target, result in zip(request.targets, results):
        label = str(getattr(target, "name", "") or getattr(target, "host", "target"))
        messages = []
        node = {
            "node": label, "ok": False, "messages": messages,
            "notes": [], "cards": [], "selected": [], "skipped": [],
            "compute_label": "", "rows": [],
        }
        nodes.append(node)
        try:
            rc = int(result.get("rc", 255))
        except (TypeError, ValueError):
            rc = 255
        stdout = str(result.get("stdout") or "")
        stderr = str(result.get("stderr") or "")

        if not result.get("ok") or rc != 0:
            payload = _parse_remote_payload(stdout)
            detail = payload["error"]
            if detail:
                messages.append({"level": "FAIL", "text": f"[{label}] {detail}"})
            else:
                output_lines = stderr.strip().splitlines() or stdout.strip().splitlines()
                detail = output_lines[-1] if output_lines else str(result.get("error_type") or "无输出")
                messages.append({"level": "FAIL", "text": f"[{label}] 执行失败: {detail}"})
            if stderr.strip():
                messages.append({"level": "DETAIL",
                                 "text": f"[{label}] stderr:\n{stderr.rstrip()}"})
            failed = True
            continue

        payload = _parse_remote_payload(stdout)
        node["notes"] = list(payload["notes"])
        node["cards"] = list(payload["cards"])
        node["selected"] = list(payload["selected"])
        node["skipped"] = list(payload["skipped"])
        for note in payload["notes"]:
            messages.append({"level": "INFO", "text": f"[{label}] {note}"})
        if payload["error"]:
            messages.append({"level": "FAIL", "text": f"[{label}] {payload['error']}"})
            failed = True
            continue

        cards = payload["cards"]
        if cards:
            messages.append({
                "level": "INFO",
                "text": f"[{label}] 检测到 {len(cards)} 张卡: {cards}",
            })
        if payload["skipped"]:
            messages.append({
                "level": "INFO",
                "text": f"[{label}] -rank 中以下卡不在 /dev/davinci* 中，已跳过: {payload['skipped']}",
            })
        selected = payload["selected"]
        if selected and selected != cards:
            messages.append({
                "level": "INFO",
                "text": f"[{label}] -rank 选中 {len(selected)} 张卡: {selected}",
            })
        if not cards and not payload["outcomes"]:
            messages.append({
                "level": "FAIL",
                "text": f"[{label}] 未获取到有效执行输出",
            })
            failed = True
            continue

        node_rows = []
        node_label = ""
        node_failed = False
        for card_id, card_rc, card_out, card_err in payload["outcomes"]:
            total += 1
            error = f"执行超时(>{DMI_TIMEOUT}s)" if card_rc == 124 else None
            parsed, label_text, ok, card_messages = _card_result(
                card_id, card_rc, card_out, card_err, error)
            for message in card_messages:
                messages.append({
                    "level": message["level"],
                    "text": f"[{label}] {message['text']}",
                })
            if not ok:
                failed = True
                node_failed = True
                continue
            if label_text and not node_label:
                node_label = label_text
            for row in parsed:
                row = dict(row)
                row["node"] = label
                node_rows.append(row)
            passed += 1

        node_rows.sort(key=lambda row: row["device"])
        node["compute_label"] = node_label
        node["rows"] = node_rows
        node["ok"] = not node_failed
        if node_rows:
            all_rows.extend(node_rows)

    return RunResult(
        feature=request.feature,
        ok=(not failed) and total > 0 and passed == total,
        data={"rows": all_rows, "nodes": nodes, "compute_target": compute_target,
              "passed": passed, "total": total},
        targets=list(results),
        errors=[message["text"] for node in nodes for message in node["messages"]
                if message["level"] == "FAIL"],
    )


def _emit_flops_messages(run_log, messages):
    for message in messages:
        level = message.get("level", "INFO")
        text = message.get("text", "")
        if level == "FAIL":
            run_log.fail(text)
        elif level == "DETAIL":
            run_log.detail(text)
        elif level == "WARN":
            run_log.warn(text)
        else:
            run_log.info(text)


def flops_check(args) -> int:
    run_log = RunLog(args, CHECK_ID)
    try:
        request = _request_from_args(args)
    except Exception as exc:
        run_log.fail(str(exc))
        run_log.finish_log_dir()
        return 1

    options = request.options
    dmi_type = str(options.get("dmi_type") or "mxfp4").strip().lower()
    run_log.info(f"开始 FLOPS 检测 (ascend-dmi -f -t {dmi_type})")
    if "target" in options:
        try:
            run_log.info(f"算力告警阈值(-target): {_parse_threshold_option(options['target'])}")
        except ValueError as exc:
            run_log.fail(str(exc))
            run_log.finish_log_dir()
            return 1

    result = run_feature(request, run_log=run_log)
    data = result.data or {}
    nodes = data.get("nodes") or []
    if not nodes:
        if result.errors:
            run_log.fail("; ".join(result.errors))
        run_log.finish_log_dir()
        return 1

    for node in nodes:
        _emit_flops_messages(run_log, node.get("messages") or [])
        if node.get("rows"):
            run_log.info(f"节点：{node['node']}")
            for level, line in _format_dmi_table(
                    node["rows"], node.get("compute_label", ""),
                    data.get("compute_target")):
                run_log.log(level, line)
    run_log.write_results(data.get("rows") or [])
    run_log.finish_log_dir()
    return 0 if result.ok else 1
