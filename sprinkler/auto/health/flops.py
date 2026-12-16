"""FLOPS 检测：本机加载 Ascend 环境后，对每张 NPU 并行执行 ascend-dmi 算力测试。

流程：
1. source 三个 Ascend 环境脚本（可经 ``-driver-path`` / ``-cann-path`` / ``-dmi-path``
   覆盖），捕获环境变量；
2. 在加载后的环境中执行 ``which ascend-dmi`` 并校验二进制存在且可执行；
3. 通过 /dev/davinci* 探测本机 NPU 卡，并按显式 ``-rank`` 选择待测卡
   （未指定时使用全部卡，与 device_online 一致）；
4. 多线程并行执行 ``ascend-dmi -f -t <type> -d <cardID> -q``（``-dmi-type`` 可配，
   默认 ``mxfp4``）；
5. 解析表格结果（算力列标题从表头提取），按卡号顺序用统一格式打印。
"""

import math
import os
import re
import shlex
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

from sprinkler.base.log import RunLog
from sprinkler.base.ranges import parse_range

CHECK_ID = "flops"

DRIVER_ENV = "/usr/local/Ascend/driver/bin/setenv.bash"
DEFAULT_CANN_ENV = "/usr/local/Ascend/ascend-toolkit/latest/set_env.sh"
TOOLBOX_ENV = "/usr/local/Ascend/toolbox/set_env.sh"

DAVINCI_PATTERN = re.compile(r"davinci(\d+)")

DMI_TYPES = (
    "hif4", "hif8", "hf32", "mxfp4", "fp8",
    "bf16", "int8", "mxfp8", "fp16", "fp32",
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


def _resolve_dmi_type(args, run_log: RunLog):
    """校验并返回 DMI 算力类型，未指定时默认 mxfp4。"""
    value = str(getattr(args, "dmi_type", "") or "mxfp4").strip().lower()
    if value not in DMI_TYPES:
        run_log.fail(f"不支持的 DMI 算力类型: {value}（可选: {', '.join(DMI_TYPES)}）")
        return None
    return value


def _option_passed(*names):
    """检查命令行是否显式传入某个选项（兼容 ``-x value`` 与 ``-x=value``）。"""
    for arg in sys.argv[1:]:
        for name in names:
            if arg == name or arg.startswith(name + "="):
                return True
    return False


def _resolve_script_env(args, run_log: RunLog, option_names, attr, default, label):
    """显式传入路径优先，否则使用默认路径；显式路径必须存在。"""
    if not _option_passed(*option_names):
        return default

    path = os.path.expanduser(str(getattr(args, attr, "") or "").strip())
    if not os.path.isfile(path):
        run_log.fail(f"{label} 文件不存在: {path}")
        return None

    run_log.info(f"使用 {option_names[0]} 指定的 {label}: {path}")
    return path


def _resolve_driver_env(args, run_log: RunLog):
    return _resolve_script_env(args, run_log, ("-driver-path", "-driver_path"),
                               "driver_path", DRIVER_ENV, "driver setenv")


def _resolve_cann_env(args, run_log: RunLog):
    return _resolve_script_env(args, run_log, ("-cann-path", "-cann_path"),
                               "cann_path", DEFAULT_CANN_ENV, "CANN set_env")


def _resolve_dmi_env(args, run_log: RunLog):
    return _resolve_script_env(args, run_log, ("-dmi-path", "-dmi_path"),
                               "dmi_path", TOOLBOX_ENV, "DMI toolbox set_env")


def _load_env(args, run_log: RunLog):
    """在 bash 中 source 环境脚本并返回加载后的环境变量字典。"""
    driver_env = _resolve_driver_env(args, run_log)
    if driver_env is None:
        return None

    cann_env = _resolve_cann_env(args, run_log)
    if cann_env is None:
        return None

    dmi_env = _resolve_dmi_env(args, run_log)
    if dmi_env is None:
        return None

    if not os.path.isfile(dmi_env):
        run_log.fail(f"未找到 {dmi_env}，请先安装 ascend-dmi")
        return None

    scripts = [driver_env, cann_env, dmi_env]
    missing = [path for path in scripts if not os.path.isfile(path)]
    for path in missing:
        run_log.info(f"环境脚本不存在，跳过: {path}")

    scripts = [path for path in scripts if os.path.isfile(path)]
    if not scripts:
        run_log.fail("未找到任何 Ascend 环境脚本，无法继续")
        return None

    source_cmds = " && ".join(
        f"source {shlex.quote(path)} >/dev/null" for path in scripts
    )
    try:
        result = subprocess.run(
            ["bash", "-c", f"{source_cmds} && env -0"],
            capture_output=True,
            timeout=30,
        )
    except FileNotFoundError:
        run_log.fail("未找到 bash，无法加载环境变量")
        return None
    except subprocess.TimeoutExpired:
        run_log.fail("加载环境变量超时")
        return None

    if result.returncode != 0:
        err = result.stderr.decode("utf-8", errors="replace").strip()
        run_log.fail(f"加载环境变量失败: {err or 'bash 返回非零'}")
        return None

    env = {}
    for item in result.stdout.split(b"\0"):
        if b"=" in item:
            key, value = item.split(b"=", 1)
            env[key.decode("utf-8", errors="replace")] = value.decode(
                "utf-8", errors="replace"
            )
    if not env:
        run_log.fail("环境变量为空，source 脚本可能提前退出")
        return None
    return env


def _resolve_ascend_dmi(env, run_log: RunLog):
    """在已加载环境中执行 which ascend-dmi，并校验二进制存在且可执行。"""
    try:
        result = subprocess.run(
            ["bash", "-c", "which ascend-dmi"],
            capture_output=True,
            text=True,
            timeout=10,
            env=env,
        )
    except FileNotFoundError:
        run_log.fail("未找到 bash，无法查询 ascend-dmi，请先安装 ascend-dmi")
        return None
    except subprocess.TimeoutExpired:
        run_log.fail("查询 ascend-dmi 超时，请先安装 ascend-dmi")
        return None

    binary = (result.stdout or "").strip().splitlines()
    binary = binary[0].strip() if binary else ""
    if result.returncode != 0 or not binary:
        run_log.fail("未找到 ascend-dmi 可执行文件，请先安装 ascend-dmi")
        return None

    if not os.path.isfile(binary):
        run_log.fail(f"ascend-dmi 文件不存在: {binary}，请先安装 ascend-dmi")
        return None
    if not os.access(binary, os.X_OK):
        run_log.fail(f"ascend-dmi 没有可执行权限: {binary}，请先安装 ascend-dmi")
        return None

    run_log.ok(f"ascend-dmi 路径: {binary}")
    return binary


def _detect_card_ids():
    """从 /dev/davinci<N> 设备节点探测本机 NPU 卡号。"""
    dev_dir = Path("/dev")
    if not dev_dir.exists():
        return []
    ids = []
    for path in dev_dir.glob("davinci[0-9]*"):
        match = DAVINCI_PATTERN.fullmatch(path.name)
        if match:
            ids.append(int(match.group(1)))
    return sorted(ids)


def _select_card_ids(args, detected, run_log: RunLog):
    """按显式 ``-rank`` 选择待测卡；未指定时返回全部探测到的卡。"""
    if not _option_passed("-rank"):
        return detected

    spec = str(getattr(args, "rank", "") or "").strip()
    try:
        requested = parse_range(spec)
    except ValueError as exc:
        run_log.fail(f"-rank 参数无效: {spec} ({exc})")
        return None
    if not requested:
        run_log.fail("-rank 未指定任何 NPU 编号")
        return None

    detected_set = set(detected)
    skipped = [rank for rank in requested if rank not in detected_set]
    selected = [rank for rank in requested if rank in detected_set]
    if skipped:
        run_log.info(f"-rank 中以下卡不在 /dev/davinci* 中，已跳过: {skipped}")
    if not selected:
        run_log.fail("-rank 指定的卡均不存在")
        return None
    return selected


def _run_card(card_id, binary, env, timeout, dmi_type):
    cmd = [binary, "-f", "-t", dmi_type, "-d", str(card_id), "-q"]
    try:
        result = subprocess.run(
            cmd, capture_output=True, text=True, env=env, timeout=timeout
        )
        return card_id, result.returncode, result.stdout, result.stderr, None
    except FileNotFoundError:
        return card_id, -1, "", "", "ascend-dmi 命令未找到，请先安装 ascend-dmi"
    except subprocess.TimeoutExpired:
        return card_id, -1, "", "", f"执行超时(>{timeout}s)"
    except Exception as exc:
        return card_id, -1, "", "", f"执行异常: {exc}"


def _parse_dmi_output(text):
    """解析 ascend-dmi 表格：Device / Execute Times / Duration(ms) / 算力 / Power(W)。

    不依赖列宽或分隔线长度：先定位表头，再从表头提取算力列标题（如
    ``TFLOPS@FP32`` / ``TOPS@INT8``），最后按空白分词并校验 5 个字段。
    返回 ``(rows, reason, compute_label)``。
    """
    content = str(text or "").replace("\r", "")
    rows = []
    rejects = []
    header_seen = False
    compute_label = ""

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
        if DMI_SEPARATOR_RE.match(line):
            continue
        if not header_seen:
            continue

        parts = line.split()
        if not parts[0].isdigit():
            continue
        if len(parts) != len(DMI_COLUMNS):
            rejects.append((line, f"应为 {len(DMI_COLUMNS)} 列，实际 {len(parts)} 列"))
            continue
        bad_tokens = [token for token in parts[1:]
                      if not DMI_NUMBER_RE.match(token)]
        if bad_tokens:
            rejects.append((line, f"字段非法: {', '.join(bad_tokens)}"))
            continue

        rows.append({
            "device": int(parts[0]),
            "execute_times": parts[1],
            "duration_ms": parts[2],
            "compute": parts[3],
            "power": parts[4],
        })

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


def _resolve_compute_target(args, run_log: RunLog):
    """解析显式 ``-target`` 作为算力告警阈值，返回 ``(是否指定, 阈值)``。"""
    if not _option_passed("-target"):
        return False, None

    value = getattr(args, "target", None)
    try:
        target = float(value)
    except (TypeError, ValueError):
        run_log.fail(f"-target 参数无效: {value}")
        return True, None
    if not math.isfinite(target) or target <= 0:
        run_log.fail("-target 必须是大于 0 的有限数")
        return True, None

    run_log.info(f"算力告警阈值(-target): {target}")
    return True, target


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


def flops_check(args) -> int:
    run_log = RunLog(args, CHECK_ID)

    dmi_type = _resolve_dmi_type(args, run_log)
    if dmi_type is None:
        return 1
    run_log.info(f"开始 FLOPS 检测 (ascend-dmi -f -t {dmi_type})")

    use_target, compute_target = _resolve_compute_target(args, run_log)
    if use_target and compute_target is None:
        return 1

    env = _load_env(args, run_log)
    if env is None:
        return 1
    run_log.ok("环境变量加载完成")

    binary = _resolve_ascend_dmi(env, run_log)
    if binary is None:
        return 1

    detected = _detect_card_ids()
    if not detected:
        run_log.fail("未在 /dev/davinci* 检测到可用 NPU 卡")
        return 1
    run_log.info(f"检测到 {len(detected)} 张卡: {detected}")

    card_ids = _select_card_ids(args, detected, run_log)
    if card_ids is None:
        return 1
    if card_ids != detected:
        run_log.info(f"-rank 选中 {len(card_ids)} 张卡: {card_ids}")

    outcomes = []
    with ThreadPoolExecutor(max_workers=len(card_ids)) as executor:
        futures = [
            executor.submit(_run_card, card_id, binary, env, DMI_TIMEOUT, dmi_type)
            for card_id in card_ids
        ]
        for future in as_completed(futures):
            outcomes.append(future.result())
    outcomes.sort(key=lambda item: item[0])

    rows = []
    compute_label = ""
    passed = 0
    for card_id, returncode, stdout, stderr, error in outcomes:
        if returncode != 0 or error:
            detail = error
            if not detail:
                output_lines = stderr.strip().splitlines() or stdout.strip().splitlines()
                detail = output_lines[-1] if output_lines else "无输出"
            run_log.fail(f"NPU Card {card_id} 执行失败 (rc={returncode}): {detail}")
            if stdout.strip():
                run_log.detail(f"[card {card_id}] stdout:\n{stdout.rstrip()}")
            if stderr.strip():
                run_log.detail(f"[card {card_id}] stderr:\n{stderr.rstrip()}")
            continue

        parsed, reason, label = _parse_dmi_output(stdout)
        if not parsed:
            run_log.fail(f"NPU Card {card_id} 执行成功但未解析到有效结果: {reason}")
            run_log.detail(f"[card {card_id}] stdout:\n{stdout.rstrip()}")
            continue

        if label and not compute_label:
            compute_label = label
        rows.extend(parsed)
        passed += 1

    rows.sort(key=lambda row: row["device"])
    if rows:
        for level, line in _format_dmi_table(rows, compute_label, compute_target):
            run_log.log(level, line)

    run_log.write_results(rows)
    run_log.finish_log_dir()
    return 0 if passed == len(card_ids) else 1
