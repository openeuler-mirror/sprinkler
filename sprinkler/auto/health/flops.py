"""FLOPS 检测：本机加载 Ascend 环境后，对每张 NPU 并行执行 ascend-dmi 算力测试。

流程：
1. source 三个 Ascend 环境脚本，捕获加载后的环境变量；
2. 在加载后的环境中执行 ``which ascend-dmi`` 并校验二进制存在且可执行；
3. 通过 /dev/davinci* 设备节点探测本机 NPU 卡数量（与 device_online 一致）；
4. 多线程并行执行 ``ascend-dmi -f -t mxfp4 -d <cardID> -q``；
5. 解析表格结果，按卡号顺序用统一格式打印。
"""

import os
import re
import shlex
import subprocess
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

from sprinkler.base.log import RunLog

CHECK_ID = "flops"

ENV_SCRIPTS = [
    "/usr/local/Ascend/driver/bin/setenv.bash",
    "/usr/local/Ascend/ascend-toolkit/latest/set_env.sh",
    "/usr/local/Ascend/toolbox/set_env.sh",
]

TOOLBOX_ENV = "/usr/local/Ascend/toolbox/set_env.sh"

DAVINCI_PATTERN = re.compile(r"davinci(\d+)")

DMI_HEADER_RE = re.compile(r"\bDevice\b.*\bTFLOPS\b", re.IGNORECASE)
DMI_SEPARATOR_RE = re.compile(r"^\s*-{3,}\s*$")
DMI_NUMBER_RE = re.compile(r"^[+-]?[\d,]+(?:\.\d+)?$")

DMI_COLUMNS = (
    ("device", "Device"),
    ("execute_times", "Execute Times"),
    ("duration_ms", "Duration(ms)"),
    ("tflops", "TFLOPS@MXFP4"),
    ("power", "Power(W)"),
)

DMI_TIMEOUT = 600


def _load_env(run_log: RunLog):
    """在 bash 中 source 环境脚本并返回加载后的环境变量字典。"""
    if not os.path.isfile(TOOLBOX_ENV):
        run_log.fail(f"未找到 {TOOLBOX_ENV}，请先安装 ascend-dmi")
        return None

    missing = [path for path in ENV_SCRIPTS if not os.path.isfile(path)]
    for path in missing:
        run_log.info(f"环境脚本不存在，跳过: {path}")

    scripts = [path for path in ENV_SCRIPTS if os.path.isfile(path)]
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


def _run_card(card_id, binary, env, timeout):
    cmd = [binary, "-f", "-t", "mxfp4", "-d", str(card_id), "-q"]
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
    """解析 ascend-dmi 表格：Device / Execute Times / Duration(ms) / TFLOPS@MXFP4 / Power(W)。

    不依赖列宽或分隔线长度：先定位表头，再按空白分词并校验 5 个字段。
    返回 ``(rows, reason)``，成功时 reason 为空串，失败时给出具体原因。
    """
    content = str(text or "").replace("\r", "")
    rows = []
    rejects = []
    header_seen = False

    for raw in content.splitlines():
        line = raw.strip()
        if not line:
            continue
        if DMI_HEADER_RE.search(line):
            header_seen = True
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
            "tflops": parts[3],
            "power": parts[4],
        })

    if rows:
        return rows, ""
    if not content.strip():
        return rows, "无输出"
    if not header_seen:
        return rows, "未找到 DMI 表头（输出可能不是 mxfp4 表格）"
    if rejects:
        line, reason = rejects[0]
        return rows, f"表头后存在无法解析的数据行（{reason}）: {line}"
    return rows, "已找到表头但无数据行"


def _format_dmi_table(rows):
    """把解析结果按固定 5 列对齐打印。"""
    headers = [label for _, label in DMI_COLUMNS]
    values = [[str(row[key]) for key, _ in DMI_COLUMNS] for row in rows]
    widths = [max([len(headers[index])] + [len(row[index]) for row in values])
              for index in range(len(headers))]
    border = "+-" + "-+-".join("-" * width for width in widths) + "-+"

    def line(cells):
        return "| " + " | ".join(cell.ljust(widths[index])
                                 for index, cell in enumerate(cells)) + " |"

    lines = [border, line(headers), border]
    lines.extend(line(cells) for cells in values)
    lines.append(border)
    return "\n".join(lines)


def flops_check(args) -> int:
    run_log = RunLog(args, CHECK_ID)
    run_log.info("开始 FLOPS 检测 (ascend-dmi -f -t mxfp4)")

    env = _load_env(run_log)
    if env is None:
        return 1
    run_log.ok("环境变量加载完成")

    binary = _resolve_ascend_dmi(env, run_log)
    if binary is None:
        return 1

    card_ids = _detect_card_ids()
    if not card_ids:
        run_log.fail("未在 /dev/davinci* 检测到可用 NPU 卡")
        return 1
    run_log.info(f"检测到 {len(card_ids)} 张卡: {card_ids}")

    outcomes = []
    with ThreadPoolExecutor(max_workers=len(card_ids)) as executor:
        futures = [
            executor.submit(_run_card, card_id, binary, env, DMI_TIMEOUT)
            for card_id in card_ids
        ]
        for future in as_completed(futures):
            outcomes.append(future.result())
    outcomes.sort(key=lambda item: item[0])

    rows = []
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

        parsed, reason = _parse_dmi_output(stdout)
        if not parsed:
            run_log.fail(f"NPU Card {card_id} 执行成功但未解析到有效结果: {reason}")
            run_log.detail(f"[card {card_id}] stdout:\n{stdout.rstrip()}")
            continue

        rows.extend(parsed)
        passed += 1

    rows.sort(key=lambda row: row["device"])
    if rows:
        for line in _format_dmi_table(rows).splitlines():
            run_log.info(line)

    run_log.write_results(rows)
    run_log.finish_log_dir()
    return 0 if passed == len(card_ids) else 1
