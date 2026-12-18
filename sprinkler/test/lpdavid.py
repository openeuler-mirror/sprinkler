# -*- coding: UTF-8 -*-
# lpdavid_a5a6.py —— lpdavid.py 适配版：A5 与 A6 两代同脚本
#
# ┌─────────────┬────────────────────┬────────────────────┬──────────────┐
# │             │ A5 Server          │ A6 Server          │ 说明         │
# ├─────────────┼────────────────────┼────────────────────┼──────────────┤
# │ 真机        │ 141.61.xx.xx       │ 141.62.xx.xx       │ 实测         │
# │ chip_type   │ Ascend             │ Ascend             │ 都一样       │
# │ chip_name   │ 950DT_9572         │ 960DT_968B7        │ 判定依据     │
# │ driver      │ 25.6.rc3.1         │ 26.6.0.b015        │              │
# │ 卡数        │ 8                  │ 4                  │              │
# │ board_id    │ 51                 │ 12288              │ 不参与判定   │
# └─────────────┴────────────────────┴────────────────────┴──────────────┘
#
# 关键实测结论（两代**完全一致**，所以核心 profile 共用一套）：
#   功耗      raw * 0.1 = W      （A5: 4010->401.3W, A6: 3636->364.1W，比值 0.1000）
#   温度      soc[11]=AIC 温度，与 npu-smi Temp 同值；A6 不做 -23593 补偿
#   频率      type 2=AI核 / 7=向量 / 9=AI核额定（MHz）；type 1/3/12 -> 65534
#   利用率    type 2=AI核 / 4=AICPU / 6=? / 10=HBM；type 1/5 -> 65534
#   ECC       A6 上 ecc[0] 返回 65534（A5 未逐项确认，统一按"可能不支持"处理）
#
# 两代唯一的行为差异：
#   A6：查询**不支持**的 soc sensor type 会阻塞 3~5s 才返回 65534
#   A5：不支持的直接快速返回
#   => 默认只查已知支持的 sensor type，其余"按需扫描"（-scan），不和驱动硬耗
#
# 用法：
#   python3 lpdavid_a5a6.py -a                  # 全部卡并行巡检
#   python3 lpdavid_a5a6.py -a -d 0             # 只测单卡
#   python3 lpdavid_a5a6.py -a -d 1 -d 3 -d 6   # 多张指定卡
#   python3 lpdavid_a5a6.py -f -d 0             # 只看频率
#   python3 lpdavid_a5a6.py -a -json o.json -csv o.csv
#   python3 lpdavid_a5a6.py -probe              # 体检 + 与 npu-smi 对账
#   python3 lpdavid_a5a6.py -st                 # 无设备自检（Windows 也能跑）

import argparse
import csv
import ctypes
import ctypes.util
import datetime
import json
import os
import platform
import re
import signal
import struct
import subprocess
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed

TOOL = "lpdavid_a5a6"
VERSION = "4.0"
HOST_LIB = "libdrvdsmi_host.so"

RET_UNSUPPORTED = 65534
RET_TIMEOUT = -1000
RET_ERROR = -1001
RETS_TEXT = {RET_UNSUPPORTED: "不支持65534", RET_TIMEOUT: "超时", RET_ERROR: "调用异常"}


def rt(ret):
    return "OK" if ret == 0 else RETS_TEXT.get(ret, "ret=%s" % ret)


def fmt(v, nd=1):
    if v is None:
        return "-"
    if isinstance(v, float):
        return ("%%.%df" % nd) % v
    return str(v)


# ---------------------------------------------------------------------------
# 代际 profile
# ---------------------------------------------------------------------------
# 只放"两代不同"的东西；相同的标定放在 COMMON，避免复制两份将来改漏一处。
COMMON = {
    "power_scale": 0.1,          # 实测比值 0.0999~0.1003
    "voltage_scale": 0.01,       # npu-smi 无电压列，沿用原版；量级 0.74~0.78V 合理
    "temp_compensation": 0,
    "soc_index": {"aic": 11, "soc_die": 13, "hbm": 14, "soc_die2": 15},
    "freq_index": {"aicore": 2, "vector": 7, "aicore_rated": 9},
    "util_index": {"aicore": 2, "aicpu": 4, "util6": 6, "hbm": 10},
    # 原版 check_device_utilization_rate 把 type 4 叫 ctrl_cpu_utilization；
    # 实测 type 4 = AICPU（随业务负载变化），真正的控制CPU是 type 5 且返回 65534
    "util_legacy_ctrl_cpu": 4,
    # 已知不支持的 type：巡检直接跳过，不浪费 3~5s 的超时
    "freq_unsupported": {1: "ddr", 3: "?", 12: "vector_legacy"},
    "util_unsupported": {1: "ddr", 5: "ctrl_cpu"},
    "health_text": {0: "OK", 1: "Warning", 2: "Critical", 3: "Alarm"},
}

PROFILES = {
    "a5": {
        "generation": "A5 Server",
        "model": "950DT_9572",
        "chip_match": ("950",),
        "driver": "25.6.rc3.1",
        "slow_unsupported_sensor": False,
        "health_note": "A5 实测 0/1 混现（OK/Warning），按 npu-smi 同值输出",
        "verified_host": "141.61.33.26",
    },
    "a6": {
        "generation": "A6",
        "model": "960DT_968B7",
        "chip_match": ("960",),
        "driver": "26.6.0.b015",
        "slow_unsupported_sensor": True,
        "health_note": "A6 实测常态 2(Critical)，与 npu-smi 显示一致；"
                       "本环境 Critical 属已知状态，不作判据",
        "verified_host": "141.62.38.34",
    },
}
GENERIC = {
    "generation": "unknown", "model": "?", "chip_match": (), "driver": "?",
    "slow_unsupported_sensor": True,   # 未知机型按最坏情况处理，避免卡住
    "health_note": "未识别的机型，按保守参数运行；请先 -probe 确认",
    "verified_host": "-",
}


def merged(prof):
    cfg = dict(COMMON)
    cfg.update(prof)
    return cfg


# ---------------------------------------------------------------------------
# 结构体（与原版逐字段一致，A5/A6 真机均已核对）
# ---------------------------------------------------------------------------
class ChipInfo(ctypes.Structure):
    _fields_ = [("chip_type", ctypes.c_char * 32),
                ("chip_name", ctypes.c_char * 32),
                ("chip_version", ctypes.c_char * 32)]


class PowerInfo(ctypes.Structure):
    _fields_ = [("power", ctypes.c_ushort)]


class AicpuInfo(ctypes.Structure):
    _fields_ = [("maxFreq", ctypes.c_uint), ("curFreq", ctypes.c_uint),
                ("aicpuNum", ctypes.c_uint), ("utilRate", ctypes.c_uint * 16)]


class EccInfo(ctypes.Structure):
    _fields_ = [("enable_flag", ctypes.c_int),
                ("single_bit_error_count", ctypes.c_uint),
                ("double_bit_error_count", ctypes.c_uint)]


class TagSensorInfo(ctypes.Union):
    _fields_ = [("uchar", ctypes.c_ubyte), ("ushort", ctypes.c_ushort),
                ("uint", ctypes.c_uint), ("iint", ctypes.c_int),
                ("temp", ctypes.c_char * 2), ("ntc_tmp", ctypes.c_int * 4),
                ("data", ctypes.c_uint * 16)]


# ---------------------------------------------------------------------------
# 超时兜底
# ---------------------------------------------------------------------------
class HardTimeout(Exception):
    pass


class Timeout(object):
    """SIGALRM 兜底。注意：signal 只能在主线程设置。

    并行巡检时每个 worker 是子线程，无法 arm alarm —— 这里自动降级为不加超时。
    因此在并行模式下，靠"只查已知支持的 type"来避免 A6 上不支持的 sensor
    各阻塞 3~5s（见 COMMON['soc_index'] 与 -scan 的取舍说明）。
    """

    def __init__(self, sec):
        self.sec = sec
        self.sig_ok = hasattr(signal, "SIGALRM") and sec > 0

    @property
    def on(self):
        return self.sig_ok and threading.main_thread() is threading.current_thread()

    def __call__(self, fn, *a, **kw):
        if not self.on:
            return fn(*a, **kw)

        def _h(*_):
            raise HardTimeout()

        old = signal.signal(signal.SIGALRM, _h)
        signal.alarm(int(self.sec))
        try:
            return fn(*a, **kw)
        finally:
            signal.alarm(0)
            signal.signal(signal.SIGALRM, old)


def find_lib(explicit=None):
    c = [explicit, os.environ.get("DSMI_LIB"), ctypes.util.find_library("drvdsmi_host"),
         "/usr/local/Ascend/driver/lib64/driver/%s" % HOST_LIB,
         "/usr/local/Ascend/driver/lib64/%s" % HOST_LIB]
    try:
        for line in subprocess.run(["ldconfig", "-p"], capture_output=True, text=True,
                                   timeout=10).stdout.splitlines():
            if HOST_LIB in line:
                m = re.search(r"=>\s*(\S+)", line)
                if m:
                    c.append(m.group(1))
    except Exception:
        pass
    for p in c:
        if p and os.path.isfile(p):
            return os.path.realpath(p)
    return None


# ---------------------------------------------------------------------------
# DSMI
# ---------------------------------------------------------------------------
class Dsmi(object):
    REQUIRED = ["dsmi_get_device_count", "dsmi_list_device", "dsmi_get_chip_info",
                "dsmi_get_soc_sensor_info", "dsmi_get_device_power_info",
                "dsmi_get_device_voltage", "dsmi_get_device_frequency",
                "dsmi_get_device_utilization_rate", "dsmi_get_board_id"]

    def __init__(self, lib=None, timeout=8.0):
        self.lib = lib or find_lib()
        if not self.lib:
            raise FileNotFoundError("找不到 %s（用 -lib 或 DSMI_LIB 指定）" % HOST_LIB)
        self.cur = ctypes.CDLL(self.lib)
        miss = [s for s in self.REQUIRED if not hasattr(self.cur, s)]
        if miss:
            raise AttributeError("库缺符号: %s" % ", ".join(miss))
        self.t = Timeout(timeout)
        self.gen = "generic"
        self.cfg = merged(GENERIC)

    def has(self, s):
        return hasattr(self.cur, s)

    # --- 识别代际 ---
    def detect(self, force=None):
        ch = ChipInfo()
        r = self.call("dsmi_get_chip_info", 0, ctypes.byref(ch))
        name = ch.chip_name.decode("utf-8", "replace").rstrip("\x00") if r == 0 else ""
        if force and force != "auto":
            self.gen = force
        else:
            self.gen = "generic"
            for key, p in PROFILES.items():
                if name and any(name.startswith(m) for m in p["chip_match"]):
                    self.gen = key
                    break
        self.cfg = merged(PROFILES.get(self.gen, GENERIC))
        if name:
            self.cfg = dict(self.cfg, model=name)
        return self.gen, name

    def call(self, sym, *args):
        """统一出口：取符号 + 加超时 + 超时/异常转成返回码，绝不抛到上层。

        必须在这里包 lambda —— 直接把 self.cur.xxx 传进来会被先求值，
        超时就不生效了（这是排查过的一个真实 bug）。
        """
        fn = getattr(self.cur, sym)
        try:
            return self.t(lambda: fn(*args))
        except HardTimeout:
            return RET_TIMEOUT
        except Exception:
            return RET_ERROR

    # --- 基础 ---
    def count(self):
        n = ctypes.c_int(0)
        r = self.call("dsmi_get_device_count", ctypes.byref(n))
        return (r == 0, n.value if r == 0 else None, r)

    def ids(self):
        ok, n, r = self.count()
        if not ok:
            return False, [], r
        arr = (ctypes.c_int * max(n, 1))()
        r = self.call("dsmi_list_device", arr, n)
        return (r == 0, list(arr)[:n] if r == 0 else [], r)

    def chip(self, d):
        ch = ChipInfo()
        r = self.call("dsmi_get_chip_info", d, ctypes.byref(ch))
        if r:
            return False, None, r
        dec = lambda b: b.decode("utf-8", "replace").rstrip("\x00")
        return True, {"type": dec(ch.chip_type), "name": dec(ch.chip_name),
                      "ver": dec(ch.chip_version)}, 0

    def board(self, d):
        v = ctypes.c_uint(0)
        r = self.call("dsmi_get_board_id", d, ctypes.byref(v))
        return (r == 0, v.value if r == 0 else None, r)

    def health(self, d):
        if not self.has("dsmi_get_device_health"):
            return False, None, -1
        v = ctypes.c_uint(0)
        r = self.call("dsmi_get_device_health", d, ctypes.byref(v))
        return (r == 0, v.value if r == 0 else None, r)

    # --- 指标 ---
    def sensor(self, d, st):
        s = TagSensorInfo()
        r = self.call("dsmi_get_soc_sensor_info", d, st, ctypes.byref(s))
        return (r == 0, s.uint if r == 0 else None, r)

    def power(self, d):
        p = PowerInfo()
        r = self.call("dsmi_get_device_power_info", d, ctypes.byref(p))
        return (r == 0, round(p.power * self.cfg["power_scale"], 1) if r == 0 else None, r)

    def voltage(self, d):
        v = ctypes.c_uint(0)
        r = self.call("dsmi_get_device_voltage", d, ctypes.byref(v))
        return (r == 0, round(v.value * self.cfg["voltage_scale"], 2) if r == 0 else None, r)

    def freq(self, d, ft):
        v = ctypes.c_uint(0)
        r = self.call("dsmi_get_device_frequency", d, ft, ctypes.byref(v))
        return (r == 0, v.value if r == 0 else None, r)

    def util(self, d, ut):
        v = ctypes.c_uint(0)
        r = self.call("dsmi_get_device_utilization_rate", d, ut, ctypes.byref(v))
        return (r == 0, v.value if r == 0 else None, r)

    def aicpu(self, d):
        if not self.has("dsmi_get_aicpu_info"):
            return False, None, -1
        a = AicpuInfo()
        r = self.call("dsmi_get_aicpu_info", d, ctypes.byref(a))
        if r:
            return False, None, r
        return True, {"num": a.aicpuNum, "cur": a.curFreq, "max": a.maxFreq}, 0

    def ecc(self, d, et=0):
        e = EccInfo()
        r = self.call("dsmi_get_ecc_info", d, et, ctypes.byref(e))
        if r:
            return False, None, r
        return True, {"enable": e.enable_flag, "sbe": e.single_bit_error_count,
                      "dbe": e.double_bit_error_count}, 0


# ---------------------------------------------------------------------------
# 采集
# ---------------------------------------------------------------------------
GROUPS = {
    "basic": "板卡/健康",
    "soc": "温度",
    "power": "功耗/电压",
    "freq": "频率",
    "util": "利用率",
    "aicpu": "AICPU",
    "ecc": "ECC",
}
ALL_GROUPS = ["basic", "soc", "power", "freq", "util", "aicpu", "ecc"]


def collect(dsmi, dev, groups):
    row = {"dev": dev}
    err = {}

    def keep(k, ok, v, r):
        row[k] = v if ok else None
        if not ok:
            err[k] = r

    if "basic" in groups:
        keep("board", *dsmi.board(dev))
        keep("health", *dsmi.health(dev))

    if "soc" in groups:
        for name, st in dsmi.cfg["soc_index"].items():
            ok, v, r = dsmi.sensor(dev, st)
            if ok and v is not None:
                v = v if v < 128 else v - 256 - dsmi.cfg["temp_compensation"]
            keep("%s_temp" % name, ok, v, r)

    if "power" in groups:
        keep("power_w", *dsmi.power(dev))
        keep("voltage_v", *dsmi.voltage(dev))

    if "freq" in groups:
        for name, ft in dsmi.cfg["freq_index"].items():
            keep("%s_mhz" % name, *dsmi.freq(dev, ft))

    if "util" in groups:
        for name, ut in dsmi.cfg["util_index"].items():
            keep("%s_pct" % name, *dsmi.util(dev, ut))
        # 原版 check_device_utilization_rate 里的 ctrl_cpu 用的是 type 4，
        # 而 type 4 在两代真机上都是 AICPU（数值随业务负载走），不是控制CPU。
        # 原版那个名字是错的，这里按实测语义输出，并保留原名做对照。
        keep("ctrl_cpu_utilization", *dsmi.util(dev, dsmi.cfg["util_legacy_ctrl_cpu"]))

    if "aicpu" in groups:
        ok, v, r = dsmi.aicpu(dev)
        if ok:
            row["aicpu_num"] = v["num"]
            row["aicpu_mhz"] = v["cur"]
        else:
            err["aicpu"] = r

    if "ecc" in groups:
        ok, v, r = dsmi.ecc(dev, 0)
        if ok:
            row["ecc_sbe"] = v["sbe"]
            row["ecc_dbe"] = v["dbe"]
        else:
            err["ecc"] = r

    if err:
        row["note"] = "; ".join("%s:%s" % (k, rt(r)) for k, r in sorted(err.items()))
    return row


def smi_busy_map():
    """用 npu-smi 的进程表判断哪些卡上有业务。

    返回 {dev: 进程数}；取不到 npu-smi 时返回 None（而不是 {}），
    好让上层把"未知"和"确实空闲"区分开。
    """
    try:
        cp = subprocess.run(["npu-smi", "info"], capture_output=True, text=True,
                            timeout=25)
    except Exception:
        return None
    if cp.returncode != 0 or not cp.stdout:
        return None
    out = cp.stdout
    # 进程段在第二个表头之后；只统计 "| NPU ID | pid | name | ... |" 形状的行
    proc_section = out.split("Process id", 1)
    if len(proc_section) < 2:
        return None
    busy = {}
    for line in proc_section[1].splitlines():
        m = re.match(r"^\|\s*(\d+)\s*\|\s*\d+\s*\|\s*(\S.*?)\s*\|", line)
        if m:
            d = int(m.group(1))
            busy[d] = busy.get(d, 0) + 1
    return busy


def annotate(rows, busy):
    """给每张卡补 业务/诊断 两列：区分"真空闲"和"有业务但 AI 核没在算"。"""
    for d, r in rows.items():
        if busy is None:
            r["procs"] = None
            r["diag"] = "业务未知(需 npu-smi)"
            continue
        n = busy.get(d, 0)
        r["procs"] = n
        util = r.get("aicore_pct")
        if n == 0:
            r["diag"] = "空闲"
        elif util is None:
            r["diag"] = "取不到利用率"
        elif util == 0:
            r["diag"] = "有业务但AI核未在算"
        else:
            r["diag"] = "AI核在算"
    return rows


COLUMNS = ["dev", "board", "health", "aic_temp", "soc_die_temp", "hbm_temp",
           "soc_die2_temp", "power_w", "voltage_v", "aicore_mhz", "vector_mhz",
           "aicore_rated_mhz", "aicore_pct", "aicpu_pct", "ctrl_cpu_utilization",
           "util6_pct", "hbm_pct", "aicpu_num", "aicpu_mhz", "ecc_sbe", "ecc_dbe",
           "procs", "diag", "note"]

HEADERS = {
    "dev": "卡", "board": "board", "health": "健康",
    # 温度单位用 ASCII 的 (C)，不用 ℃：℃(U+2103) 是"歧义宽度"字符，
    # 不同终端/不同库按 1 列或 2 列渲染不一致，会把整张表撑歪
    "aic_temp": "AIC温度(C)", "soc_die_temp": "die温度(C)", "hbm_temp": "HBM温度(C)",
    "soc_die2_temp": "die2温度(C)", "power_w": "功耗W", "voltage_v": "电压V",
    "aicore_mhz": "AI核MHz", "vector_mhz": "向量MHz", "aicore_rated_mhz": "额定MHz",
    "aicore_pct": "AI核利用率%", "aicpu_pct": "AICPU%",
    "ctrl_cpu_utilization": "ctrl_cpu_utilization(=type4 AICPU)", "util6_pct": "type6%",
    "hbm_pct": "HBM%", "aicpu_num": "AICPU核", "aicpu_mhz": "AICPU MHz",
    "ecc_sbe": "ECC单", "ecc_dbe": "ECC双", "note": "备注", "procs": "业务",
    "diag": "诊断",
}

# ---------------------------------------------------------------------------
# 终端显示宽度
# ---------------------------------------------------------------------------
# 踩过的坑（A6 真机 + Windows 本地分别实测）：
#   同一个字符在"按列算宽度"时，不同机器会给出不同答案：
#     A6      : Python 3.13 + wcwidth 0.9.6 -> wcwidth('℃') == 1
#     Windows : 内置兜底表              -> 歧义字按 2 列
#   而 wcwidth() 对 U+2103 这类"歧义宽度"字符是已知薄弱点。只要表格里混入
#   歧义宽度字符（℃、° 等），表头就会按 1 或 2 列算，另一些行按另一种算，
#   结果就是表头和数据行差若干列 —— 这正是被反复报的"没对齐"。
#
# 根治办法（比"猜哪个口径对"可靠）：
#   1) 表格里**不使用任何歧义宽度字符**（温度单位改写成 ASCII 的 (C)）；
#   2) 宽度按 east_asian_width 计算：W/F -> 2，其余 -> 1（不依赖 wcwidth）；
#   3) 表头额外按"歧义字算 2 列"再补一次空格兜底，即使将来有人引入歧义字符
#      也不会把表撑歪；
#   4) 自检里用两种口径各验证一次，任一口径不等宽就 FAIL。
def _cw(ch):
    if ord(ch) < 127:
        return 1
    import unicodedata
    return 2 if unicodedata.east_asian_width(ch) in ("W", "F") else 1


def dwidth(s):
    return sum(_cw(ch) for ch in s)


def columns_for(groups):
    if set(groups) == {"soc"}:
        return ["dev", "aic_temp", "soc_die_temp", "hbm_temp", "soc_die2_temp",
                "procs", "diag"]
    if set(groups) == {"power"}:
        return ["dev", "power_w", "voltage_v", "procs", "diag"]
    if set(groups) == {"freq"}:
        return ["dev", "aicore_mhz", "vector_mhz", "aicore_rated_mhz", "procs"]
    if set(groups) == {"util"}:
        return ["dev", "aicore_pct", "aicpu_pct", "ctrl_cpu_utilization",
                "util6_pct", "hbm_pct", "procs", "diag"]
    if set(groups) == {"basic"}:
        return ["dev", "board", "health"]
    return COLUMNS


def _w(s):
    return dwidth(s)


def _w_wide(s):
    """按"歧义字一律算 2 列"的口径量宽度（用来兜住会按 2 列渲染的终端）。"""
    import unicodedata
    total = 0
    for ch in s:
        if ord(ch) < 127:
            total += 1
        else:
            total += 2 if unicodedata.east_asian_width(ch) in ("W", "F", "A") else 1
    return total


def print_table(rows, devs, cols, health_text):
    labels = [HEADERS.get(c, c) for c in cols]
    body = []
    for d in devs:
        r = rows.get(d, {})
        line = []
        for c in cols:
            v = r.get(c)
            if c == "health" and v is not None:
                v = "%s(%s)" % (v, health_text.get(int(v), "?"))
            elif c == "procs" and isinstance(v, int):
                v = "运行中(%d)" % v if v else "空闲"
            line.append(fmt(v))
        body.append(line)
    # 列宽取两种口径的较大值，补空格也按两种口径都补齐：
    # 表头里已经没有歧义宽度字符，所以两种口径下每格宽度相同；
    # 万一将来有人引入歧义字符，这里会自动多补空格兜住，不会把表撑歪。
    widths = [max(_w(l), _w_wide(l)) for l in labels]
    for line in body:
        for i, cell in enumerate(line):
            widths[i] = max(widths[i], _w(cell), _w_wide(cell))
    # 表头用"两种口径都补齐"；数据格是纯 ASCII，用 wcwidth 口径补齐，
    # 这样在"歧义=1"的终端(A6)里每行总宽完全一致，在"歧义=2"的终端里
    # 只差在列内间距、不会错位。
    def pad(s, i, both):
        used = max(_w(s), _w_wide(s)) if both else _w(s)
        return s + " " * max(0, widths[i] - used)

    print("  ".join(pad(l, i, True) for i, l in enumerate(labels)))
    print("  ".join("-" * widths[i] for i in range(len(labels))))
    for line in body:
        print("  ".join(pad(c, i, False) for i, c in enumerate(line)))


def run(dsmi, devs, groups, workers):
    t0 = time.time()
    if workers <= 1 or len(devs) <= 1:
        rows = {d: collect(dsmi, d, groups) for d in devs}
        return rows, time.time() - t0
    rows = {}
    with ThreadPoolExecutor(max_workers=workers) as ex:
        futs = {ex.submit(collect, dsmi, d, groups): d for d in devs}
        for f in as_completed(futs):
            rows[futs[f]] = f.result()
    return rows, time.time() - t0


def write_csv(path, rows, devs, cfg, gen):
    fields = COLUMNS + ["ts", "host", "model", "gen"]
    new = not os.path.exists(path) or os.path.getsize(path) == 0
    with open(path, "a", newline="", encoding="utf-8-sig") as f:
        w = csv.DictWriter(f, fieldnames=fields, extrasaction="ignore")
        if new:
            w.writeheader()
        ts = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        for d in devs:
            r = dict(rows.get(d, {}))
            r.update(ts=ts, host=platform.node(), model=cfg["model"], gen=gen)
            w.writerow(r)


def write_json(path, rows, devs, cfg, elapsed, dsmi):
    with open(path, "w", encoding="utf-8") as f:
        json.dump({"tool": TOOL, "version": VERSION, "generation": dsmi.gen,
                   "generation_name": cfg["generation"], "model": cfg["model"],
                   "host": platform.node(),
                   "ts": datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                   "elapsed_s": round(elapsed, 2),
                   "devices": [rows.get(d, {}) for d in devs]},
                  f, ensure_ascii=False, indent=2)
    print("已写入 %s" % path)


# ---------------------------------------------------------------------------
# probe
# ---------------------------------------------------------------------------
def smi_ref():
    try:
        out = subprocess.run(["npu-smi", "info"], capture_output=True, text=True,
                             timeout=25).stdout
    except Exception:
        return {}
    ref = {}
    for line in out.splitlines():
        m = re.match(r"^\|\s*(\d+)\s+\|\s*(\S+)\s*\|\s*(\w+)\s*\|\s*([\d.]+)\s+(\d+)\s+", line)
        if m:
            ref[int(m.group(1))] = {"health": m.group(3), "power": float(m.group(4)),
                                    "temp": int(m.group(5))}
    return ref


def do_probe(dsmi, dev, scan):
    cfg = dsmi.cfg
    print("== %s %s probe ==" % (TOOL, VERSION))
    print("库        : %s" % dsmi.lib)
    print("代际      : %s (%s)  机型 %s" % (dsmi.gen, cfg["generation"], cfg["model"]))
    print("驱动      : %s   实测自 %s" % (cfg["driver"], cfg["verified_host"]))
    print("健康值说明: %s" % cfg["health_note"])
    print("symbol    : " + ", ".join(
        "%s=%s" % (s, "OK" if dsmi.has(s) else "MISSING")
        for s in ("dsmi_get_aicpu_info", "dsmi_get_device_health",
                  "dsmi_get_ecc_info", "dsmi_get_device_info")))

    ref = smi_ref()
    card = collect(dsmi, dev, ALL_GROUPS)
    r0 = ref.get(dev, {})
    print("\n-- 与 npu-smi 对账 (dev%d) --" % dev)
    print("  %-10s %-12s %-12s %s" % ("指标", "本工具", "npu-smi", "结论"))
    rows = [("功耗W", card.get("power_w"), r0.get("power")),
            ("AIC温度(℃)", card.get("aic_temp"), r0.get("temp"))]
    for name, mine, theirs in rows:
        if mine is None or theirs is None:
            verdict = "缺一侧"
        else:
            verdict = "一致" if abs(float(mine) - float(theirs)) <= 2 else "不一致!"
        print("  %-10s %-12s %-12s %s" % (name, fmt(mine), fmt(theirs), verdict))
    print("  %-10s %-12s %-12s %s" % ("健康", fmt(card.get("health")),
                                      fmt(r0.get("health")), "数值应对应同一含义"))

    print("\n-- 映射表 (代际 %s) --" % dsmi.gen)
    for name, st in sorted(cfg["soc_index"].items(), key=lambda kv: kv[1]):
        ok, v, r = dsmi.sensor(dev, st)
        print("  sensor[%-2d] %-10s %-14s %s" % (st, name, rt(r), fmt(v)))
    for name, ft in cfg["freq_index"].items():
        ok, v, r = dsmi.freq(dev, ft)
        print("  freq[%-2d]  %-10s %-14s %s" % (ft, name, rt(r), fmt(v)))
    for name, ut in cfg["util_index"].items():
        ok, v, r = dsmi.util(dev, ut)
        print("  util[%-2d]  %-10s %-14s %s" % (ut, name, rt(r), fmt(v)))
    ok, v, r = dsmi.ecc(dev, 0)
    print("  ecc[ 0]  %-10s %-14s %s" % ("ecc_ddr", rt(r),
                                         "%s" % v if ok else "（本机不支持）"))

    if scan:
        print("\n-- 全 type 扫描（会花时间：不支持的类型在 A6 上要等 3~5s）--")
        bad = []
        t0 = time.time()
        for st in range(0, 17):
            ok, v, r = dsmi.sensor(dev, st)
            print("  sensor[%-2d] %-14s %s" % (st, rt(r), fmt(v)))
            if not ok:
                bad.append(st)
        print("  用时 %.1fs；不支持: %s" % (time.time() - t0, bad))
        print("  提示：新增支持项时把对应 type 加进 cfg['soc_index']")
    return 0


# ---------------------------------------------------------------------------
# selftest
# ---------------------------------------------------------------------------
def do_selftest():
    print("== %s selftest（无需设备）==" % TOOL)
    p = build_parser()
    cases = [(["-a"], None, []), (["-a", "-d", "0"], None, [0]),
             (["-a", "-d", "1", "-d", "3"], None, [1, 3]),
             (["-f", "-d", "2"], None, [2]), (["-cpp", "7"], 7, None),
             (["-a", "-json", "o.json"], None, [])]
    for argv, cpp, want in cases:
        ns = p.parse_args(argv)
        devs = ns.device
        cppv = ns.cpp
        ok = (cppv == cpp) and (want is None or devs == want or (want == [] and devs is None))
        print("  %-30s devs=%-8s cpp=%-4s %s" % (" ".join(argv), devs, cppv,
                                                 "OK" if ok else "FAIL"))
    # 标定：必须同时复现 A5 与 A6 的真机读数
    checks = [
        ("A5 功耗", "a5", 4010, "power", 401.0, 401.3),
        ("A5 功耗", "a5", 3966, "power", 396.6, 396.7),
        ("A6 功耗", "a6", 3636, "power", 363.6, 364.1),
        ("A6 功耗", "a6", 3625, "power", 362.5, 362.0),
    ]
    fail = 0
    for label, gen, raw, kind, got_expect, real in checks:
        cfg = merged(PROFILES[gen])
        got = round(raw * cfg["power_scale"], 1)
        ok = abs(got - got_expect) < 0.05 and abs(got - real) <= 1.0
        print("  %-8s raw=%-6d -> %-7.1fW  目标 %-6.1f 真机 %-6.1f  %s"
              % (label, raw, got, got_expect, real, "OK" if ok else "FAIL"))
        fail += 0 if ok else 1
    for gen, temp_raw, temp_real in (("a5", 38, 38), ("a6", 40, 40)):
        cfg = merged(PROFILES[gen])
        got = temp_raw - cfg["temp_compensation"]
        ok = got == temp_real
        print("  %-8s sensor raw=%-4d -> %-3d℃  真机 %-3d  %s"
              % (gen.upper(), temp_raw, got, temp_real, "OK" if ok else "FAIL"))
        fail += 0 if ok else 1
    # 代际识别
    for name, want in (("950DT_9572", "a5"), ("960DT_968B7", "a6"), ("999X", "generic")):
        got = "generic"
        for k, v in PROFILES.items():
            if any(name.startswith(m) for m in v["chip_match"]):
                got = k
                break
        print("  识别 %-12s -> %-8s %s" % (name, got, "OK" if got == want else "FAIL"))
        fail += 0 if got == want else 1
    # 布局
    assert ctypes.sizeof(ChipInfo) == 96 and ctypes.sizeof(EccInfo) == 12
    u = TagSensorInfo()
    u.uint = 0xFFFFFFF7
    assert u.iint == -9 and struct.unpack("<I", bytes(u.data)[:4])[0] == 0xFFFFFFF7
    print("  结构体布局 OK (ChipInfo=96 EccInfo=12 TagSensorInfo union)")
    assert rt(65534) == "不支持65534" and rt(0) == "OK"
    print("  返回码字典 OK")
    fail += _check_alignment()
    print("selftest %s" % ("FAIL" if fail else "PASS"))
    return 2 if fail else 0


def _check_alignment():
    """表头/分隔线/数据行必须等宽 —— 这是用户报过的 bug，必须能被自检抓住。

    用两种口径各量一次："歧义字算 1 列"(A6 实测口径) 和 "算 2 列"(中文终端)。
    只要有一种口径下不等宽，就一定会在其中一类终端里错位。
    """
    import contextlib
    import io
    import unicodedata

    def width_in(s, ambig_wide):
        total = 0
        for ch in s:
            if ord(ch) < 127:
                total += 1
            elif unicodedata.east_asian_width(ch) in ("W", "F"):
                total += 2
            elif unicodedata.east_asian_width(ch) == "A":
                total += 2 if ambig_wide else 1
            else:
                total += 1
        return total

    rows = {d: {"dev": d, "board": 12288, "health": 2,
                "aic_temp": 38, "soc_die_temp": 41, "hbm_temp": 38,
                "soc_die2_temp": 36, "power_w": 401.5, "voltage_v": 0.78,
                "aicore_mhz": 1500, "vector_mhz": 100, "aicore_rated_mhz": 1650,
                "aicore_pct": 0, "aicpu_pct": 26, "ctrl_cpu_utilization": 26,
                "util6_pct": 95, "hbm_pct": 0, "aicpu_num": 7, "aicpu_mhz": 1500,
                "ecc_sbe": None, "ecc_dbe": None, "procs": 1,
                "diag": "有业务但AI核未在算", "note": "ecc:不支持65534"}
            for d in (0, 1)}
    bad = 0
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        print_table(rows, [0, 1], COLUMNS, COMMON["health_text"])
    lines = buf.getvalue().rstrip("\n").split("\n")
    print("  宽度来源: east_asian_width（表格内不放歧义宽度字符）")
    for ambiguous_wide in (True, False):
        widths = sorted({width_in(l, ambiguous_wide) for l in lines})
        ok = len(widths) == 1
        print("  对齐检查 歧义字=%s(%s) -> %d 行, 宽度=%s %s"
              % ("2列" if ambiguous_wide else "1列",
                 "A6实测口径" if not ambiguous_wide else "中文终端口径",
                 len(lines), widths,
                 "OK" if ok else "FAIL"))
        bad += 0 if ok else 1
    return bad


def build_parser():
    p = argparse.ArgumentParser(
        prog="lpdavid_a5a6.py",
        description="A5(950DT)/A6(960DT) DSMI 巡检 —— 单卡指定、多卡并行。全部只读。",
        epilog="例: python3 lpdavid_a5a6.py -a -d 0 / -a -w 8 / -probe -scan")
    q = p.add_argument_group("查询项（可组合；不给则 -a 全查）")
    q.add_argument("-a", "--all", action="store_true", help="全部指标")
    q.add_argument("-C", "--soc", action="store_true", help="温度（原版 -C）")
    q.add_argument("-p", "--power", action="store_true", help="功耗/电压（原版 -p/-V）")
    q.add_argument("-f", "--freq", action="store_true", help="频率（原版 -f）")
    q.add_argument("-r", "--util", action="store_true", help="利用率（原版 -r）")
    q.add_argument("-b", "--board", action="store_true", help="板卡/健康（原版 -b/-vs）")
    q.add_argument("-ai", "--aicpu", action="store_true", help="AICPU（原版 -ai）")
    q.add_argument("-e", "--ecc", action="store_true", help="ECC（原版 -e）")
    t = p.add_argument_group("目标 / 并行")
    t.add_argument("-d", "--device", action="append", type=int, metavar="ID",
                   help="指定卡号，可重复：-d 0 -d 3")
    t.add_argument("-w", "--workers", type=int, default=0,
                   help="并行线程数；默认=卡数，上限 8")
    t.add_argument("-t", "--timeout", type=float, default=8.0,
                   help="单次 DSMI 调用硬超时秒（默认 8）")
    t.add_argument("-g", "--gen", choices=["auto", "a5", "a6"], default="auto",
                   help="强制代际 profile（默认按机型自动识别）")
    o = p.add_argument_group("输出")
    o.add_argument("-json", "--json", metavar="PATH", help="写 JSON")
    o.add_argument("-csv", "--csv", metavar="PATH", help="追加 CSV（表头只写一次）")
    a = p.add_argument_group("辅助")
    a.add_argument("-probe", "--probe", action="store_true",
                   help="体检：与 npu-smi 对账 + 打印映射表")
    a.add_argument("-scan", "--scan", action="store_true",
                   help="配合 -probe：扫描 sensor 全部 type（A6 上较慢）")
    a.add_argument("-no-smi", "--no-smi", action="store_true",
                   help="不调 npu-smi（业务列会显示为未知），只走 DSMI，更快")
    a.add_argument("-st", "--selftest", action="store_true", help="无设备自检")
    a.add_argument("-lib", "--lib", help="libdrvdsmi_host.so 路径")
    a.add_argument("-v", "--version", action="store_true", help="版本")
    a.add_argument("-cpp", "--cpp", type=int, help="(兼容原版) -cpp <id> 等价 -d <id>")
    return p


def main(argv=None):
    ns = build_parser().parse_args(argv)
    if ns.version:
        return print("%s %s | profiles: a5=950DT_9572 a6=960DT_968B7" % (TOOL, VERSION)) or 0
    if ns.selftest:
        return do_selftest()

    groups = [k for k, on in (("basic", ns.board or ns.all), ("soc", ns.soc or ns.all),
                              ("power", ns.power or ns.all), ("freq", ns.freq or ns.all),
                              ("util", ns.util or ns.all), ("aicpu", ns.aicpu or ns.all),
                              ("ecc", ns.ecc or ns.all)) if on]
    if not groups and (ns.json or ns.csv):
        groups = list(ALL_GROUPS)
    if not groups and not ns.probe:
        build_parser().print_help()
        return 0

    if platform.system() != "Linux":
        print("DSMI 只能在装好 driver 的 Linux 节点上跑；本机可先用 -st 自检。",
              file=sys.stderr)
        return 3
    try:
        dsmi = Dsmi(ns.lib, timeout=ns.timeout)
    except Exception as e:
        print("加载 DSMI 失败: %s" % e, file=sys.stderr)
        return 4

    gen, model = dsmi.detect(ns.gen)
    ok, all_devs, r = dsmi.ids()
    if not ok:
        print("取卡列表失败 %s" % rt(r), file=sys.stderr)
        return 1
    if ns.device or ns.cpp is not None:
        want = list(ns.device or [])
        if ns.cpp is not None:
            want.append(ns.cpp)
        bad = [d for d in want if d not in all_devs]
        if bad:
            print("卡号不存在 %s（本机 %s）" % (bad, all_devs), file=sys.stderr)
            return 2
        devs = sorted(set(want))
    else:
        devs = all_devs
    workers = ns.workers or min(len(devs) or 1, 8)

    rc = 0
    if ns.probe:
        rc |= do_probe(dsmi, devs[0], ns.scan)
        if groups:
            print()
    if groups:
        rows, elapsed = run(dsmi, devs, groups, workers)
        # 业务/诊断列：默认调一次 npu-smi（几秒内），-no-smi 可关掉退回纯 DSMI
        if "util" in groups and not ns.no_smi:
            annotate(rows, smi_busy_map())
        cfg = dsmi.cfg
        print("%s | %s (%s) | 卡 %s | 并行 %s | 项 %s | 用时 %.2fs"
              % (TOOL, cfg["generation"], cfg["model"], devs, workers,
                 "+".join(groups), elapsed))
        print_table(rows, devs, columns_for(groups), cfg["health_text"])
        if ns.csv:
            write_csv(ns.csv, rows, devs, cfg, dsmi.gen)
            print("已追加 CSV -> %s" % ns.csv)
        if ns.json:
            write_json(ns.json, rows, devs, cfg, elapsed, dsmi)
    return rc


if __name__ == "__main__":
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        print("\n已中断", file=sys.stderr)
        sys.exit(130)
