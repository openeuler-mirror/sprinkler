"""5808 前台交换机与 NPU 的 SNR 状态检查。"""

import json
import math
import re
import shlex
import threading
from pathlib import Path

from sprinkler.auto.runtime.check.check_env import (
    EXPECTED_PORT_COUNT_5808,
    PAGINATION_OFF_5808,
    PORT_PREFIX_5808,
    SNR_MIN_VALUE_5808,
    SNR_MIN_VALUE_NPU,
    parse_5808_port_status,
)
from sprinkler.auto.runtime.check.items.check_item_base import CheckItemBase
from sprinkler.checker.serdes.tool import tool_present, upload_tool
from sprinkler.connect.npu_access import npu_os_command
from sprinkler.utils.utils import HCCL_ROOTINFO_PATH, int_value, parse_rootinfo_rank_macros


def _resolve_snr_threshold(args, default):
    raw = getattr(args, "target", None)
    value = default if raw is None else float(raw)
    if not math.isfinite(value) or value <= 0:
        raise ValueError("-target 必须是大于 0 的有限数")
    return value


def _threshold_text(value):
    return f"{value / 10000:g}W({value:g})" if value >= 10000 else f"{value:g}"


class CheckSnr5808(CheckItemBase):
    """SNR 状态检查：up 端口的各 lane SNR 必须大于阈值（默认 38W）。"""

    CHECK_NAME = "SNR状态检查({label})"

    @staticmethod
    def get_commands(chip_count: int = 0, slot_id: int = 0, **_kwargs) -> list[str]:
        return [PAGINATION_OFF_5808, "dis int b", "dis int hilink snr"]

    def analyze_log(self) -> bool:
        node_info = self._get_node_info()
        self.run_log.info(f"{self.CHECK_NAME} - {node_info}")
        try:
            threshold = _resolve_snr_threshold(self.args, SNR_MIN_VALUE_5808)
        except ValueError as exc:
            message = str(exc)
            self.run_log.fail(f"  [异常] {message}")
            self.anomalies.append(message)
            return False
        threshold_text = _threshold_text(threshold)

        status_blocks = self._extract_command_blocks(r"^dis int b$")
        if not status_blocks:
            message = "未找到 dis int b 命令结果，无法确定 up 端口"
            self.run_log.fail(message)
            self.anomalies.append(message)
            return False

        ports, down_ports = parse_5808_port_status(
            next(iter(status_blocks.values()))
        )
        if len(ports) != EXPECTED_PORT_COUNT_5808:
            message = (
                f"dis int b 端口数量异常: 实际{len(ports)}个, "
                f"预期{EXPECTED_PORT_COUNT_5808}个"
            )
            self.run_log.fail(f"  [异常] {message}")
            self.anomalies.append(message)
            return False

        up_ports = sorted(ports - down_ports)
        if not up_ports:
            self.run_log.log("PASS", "  [正常] 无 up 端口，跳过 SNR 检查")
            return True
        self.run_log.info(f"  检查 {len(up_ports)} 个 up 端口的 SNR")

        snr_blocks = self._extract_command_blocks(r"^dis int hilink snr$")
        if not snr_blocks:
            message = "未找到 dis int hilink snr 命令结果"
            self.run_log.fail(message)
            self.anomalies.append(message)
            return False
        snr_rows = self._parse_snr_rows(next(iter(snr_blocks.values())))

        all_ok = True
        for port in up_ports:
            values = snr_rows.get(port)
            if not values:
                all_ok = False
                message = f"{port}: 未找到有效 SNR 数据"
                self.run_log.fail(f"    - {message}")
                self.anomalies.append(message)
                continue

            abnormal = [
                (lane, value) for lane, value in values
                if value <= threshold
            ]
            if abnormal:
                all_ok = False
                detail = ", ".join(
                    f"lane{lane}={value}" for lane, value in abnormal
                )
                message = (
                    f"{port}: SNR 未大于 {threshold_text}: {detail}"
                )
                self.run_log.fail(f"    - {message}")
                self.anomalies.append(message)

        if all_ok:
            self.run_log.log(
                "PASS",
                f"  [正常] 所有 {len(up_ports)} 个 up 端口 SNR 均大于 {threshold_text}",
            )
        return all_ok

    @staticmethod
    def _parse_snr_rows(block: str) -> dict[str, list[tuple[int, int]]]:
        """解析 dis int hilink snr 输出：{接口: [(lane, snr), ...]}，忽略 '-' 占位。"""
        rows = {}
        for line in block.splitlines():
            parts = line.split()
            if len(parts) < 2 or not parts[0].startswith(PORT_PREFIX_5808):
                continue
            values = []
            for lane, token in enumerate(parts[1:], start=1):
                if token.isdigit():
                    values.append((lane, int(token)))
            rows[parts[0]] = values
        return rows


# ── NPU SNR 检查 ─────────────────────────────────────────────────────────────

NPU_SERDES_TOOL = "/root/serdestool.bin"
NPU_SNR_LANES = 4
NPU_ERROR_MARKER = "__SPRINKLER_NPU_SNR_ERROR__"
_SNR_LINE_RE = re.compile(
    r"serdes\[(?P<serdes>\d+)\]\s+macro\[(?P<macro>\d+)\]\s+"
    r"lane\[(?P<lane>\d+)\]\s+snr:\s*(?P<snr>\d+)",
    re.IGNORECASE,
)
_EYE_CMD_RE = re.compile(
    r"serdestool\.bin\s+eye\s+-i\s+(?P<udie>\d+)\s+-s\s+m(?P<macro>\d+)d(?P<lane_start>\d+)"
    r"\s+-n\s+(?P<lanes>\d+)",
    re.IGNORECASE,
)


class CheckSnrNpu(CheckItemBase):
    """NPU SNR 检查：按 rootinfo 的 udie/macro 查询 device OS serdestool eye。"""

    CHECK_NAME = "SNR状态检查"
    CONNECTION_TYPE = "npu_os"
    TARGET_TYPE = "npu_os"
    ERROR_MARKER = NPU_ERROR_MARKER
    TOOL_PATH = NPU_SERDES_TOOL
    LANES = NPU_SNR_LANES

    _rootinfo_cache = {}
    _cache_lock = threading.Lock()
    _tool_source_lock = threading.Lock()
    _tool_source_cache = None

    TOOL_CHECK_TIMEOUT = 15
    TOOL_UPLOAD_TIMEOUT = 300

    @staticmethod
    def get_commands(chip_count: int = 0, slot_id: int = 0, **_kwargs) -> list[str]:
        """NPU SNR 命令依赖目标 rank 与 rootinfo，见 get_commands_for_target。"""
        return []

    @classmethod
    def _cache_key(cls, target):
        meta = target.meta or {}
        source = str(meta.get("source") or "")
        if source == "local":
            return ("local",)
        return (source or "remote", target.host, target.port, target.user)

    @classmethod
    def _load_rootinfo(cls, target, args):
        key = cls._cache_key(target)
        with cls._cache_lock:
            if key in cls._rootinfo_cache:
                return cls._rootinfo_cache[key]
            try:
                if key[0] == "local":
                    text = Path(HCCL_ROOTINFO_PATH).read_text(encoding="utf-8", errors="ignore")
                else:
                    text = cls._read_remote_rootinfo(target, args)
                data = json.loads(text)
                if not isinstance(data, dict):
                    raise ValueError("rootinfo 顶层不是 JSON 对象")
                entry = (data, "")
            except Exception as exc:
                entry = (None, f"读取 rootinfo 失败: {type(exc).__name__}: {exc}")
            cls._rootinfo_cache[key] = entry
            return entry

    @staticmethod
    def _connect_cpu_target(target, args):
        from sprinkler.connect.base import ResultProcessor
        from sprinkler.connect.ssh import SSHOSConnector
        from sprinkler.connect.targets import ConnectionTarget

        cpu_target = ConnectionTarget(
            name=f"cpu:{target.host}", host=target.host, port=target.port,
            user=target.user, password=target.password, meta={"kind": "cpu_os"})
        connector = SSHOSConnector(args=args, result_processor=ResultProcessor())
        return connector.connect_client(cpu_target)

    @classmethod
    def _read_remote_rootinfo(cls, target, args):
        client = cls._connect_cpu_target(target, args)
        try:
            _stdin, stdout, stderr = client.exec_command(f"cat {HCCL_ROOTINFO_PATH}", timeout=30)
            out = stdout.read().decode("utf-8", "replace")
            err = stderr.read().decode("utf-8", "replace")
            rc = stdout.channel.recv_exit_status()
        finally:
            client.close()
        if rc != 0:
            raise RuntimeError(err.strip() or f"rc={rc}")
        return out

    @classmethod
    def _probe_tool_remote(cls, client, alias, path):
        command = npu_os_command(alias, f"test -x {shlex.quote(path)}", tty=False)
        try:
            _stdin, stdout, stderr = client.exec_command(command, timeout=cls.TOOL_CHECK_TIMEOUT)
            out = stdout.read().decode("utf-8", "replace")
            err = stderr.read().decode("utf-8", "replace")
            rc = stdout.channel.recv_exit_status()
        except Exception as exc:
            return None, f"检查 {alias} 上 {path} 失败: {exc}"
        if rc == 0:
            return True, ""
        if rc == 1:
            return False, ""
        detail = (err or out).strip()
        return None, f"检查 {alias} 上 {path} 失败: {detail or f'rc={rc}'}"

    @classmethod
    def _upload_tool_remote(cls, client, alias, source, path):
        remote = f"cat > {shlex.quote(path)} && chmod +x {shlex.quote(path)}"
        command = npu_os_command(alias, remote, tty=False)
        try:
            stdin, stdout, stderr = client.exec_command(command, timeout=cls.TOOL_UPLOAD_TIMEOUT)
            with open(source, "rb") as handle:
                for chunk in iter(lambda: handle.read(65536), b""):
                    stdin.write(chunk)
            stdin.flush()
            stdout.channel.shutdown_write()
            out = stdout.read().decode("utf-8", "replace")
            err = stderr.read().decode("utf-8", "replace")
            rc = stdout.channel.recv_exit_status()
        except Exception as exc:
            return False, str(exc)
        if rc == 0:
            return True, ""
        return False, (err or out).strip() or f"rc={rc}"

    @classmethod
    def _resolve_tool_source(cls):
        with cls._tool_source_lock:
            if cls._tool_source_cache:
                return cls._tool_source_cache
            from sprinkler.config.config_manager import SerdesConfigManager
            path = SerdesConfigManager().get_serdes_path()
            if path:
                cls._tool_source_cache = path
            return path

    @classmethod
    def _ensure_tool(cls, target, args, progress=None):
        """目标上缺少可执行工具时提示用户输入路径并上传，返回错误信息。"""
        meta = target.meta or {}
        rank = int_value(meta.get("rank"))
        if rank is None:
            return ""
        alias = f"npu{rank}"
        is_local = str(meta.get("source") or "") == "local"
        client = None
        try:
            if is_local:
                present = tool_present(alias, cls.TOOL_PATH, timeout=cls.TOOL_CHECK_TIMEOUT, mode="-x")
                error = ""
            else:
                try:
                    client = cls._connect_cpu_target(target, args)
                except Exception as exc:
                    return f"连接目标 CPU OS 失败: {exc}"
                present, error = cls._probe_tool_remote(client, alias, cls.TOOL_PATH)
            if error:
                return error
            if present:
                return ""
            if progress is not None:
                progress.suspend()
            try:
                source = cls._resolve_tool_source()
                if not source:
                    return f"目标 {alias} 缺少 {cls.TOOL_PATH}，未提供 serdestool.bin 路径"
                if is_local:
                    ok, message = upload_tool(source, alias, cls.TOOL_PATH)
                else:
                    ok, message = cls._upload_tool_remote(client, alias, source, cls.TOOL_PATH)
                if not ok:
                    return f"上传 {cls.TOOL_PATH} 到 {alias} 失败: {message}"
                if is_local:
                    present = tool_present(alias, cls.TOOL_PATH, timeout=cls.TOOL_CHECK_TIMEOUT, mode="-x")
                else:
                    present, error = cls._probe_tool_remote(client, alias, cls.TOOL_PATH)
                    if error:
                        return error
                if not present:
                    return f"上传完成但 {alias} 上仍找不到可执行文件 {cls.TOOL_PATH}"
                print(f"{alias}: 已上传 {source} -> {cls.TOOL_PATH}")
                return ""
            finally:
                if progress is not None:
                    progress.resume()
        finally:
            if client is not None:
                client.close()

    @classmethod
    def get_commands_for_target(cls, target, args=None, chip_count: int = 0,
                                slot_id: int = 0, progress=None, **_kwargs) -> list[str]:
        rank = int_value((target.meta or {}).get("rank"))
        if rank is None:
            return [cls._error_command("target 缺少 rank 信息")]
        root_data, error = cls._load_rootinfo(target, args)
        if error:
            return [cls._error_command(error)]
        ports_by_rank = parse_rootinfo_rank_macros(root_data)
        ports = ports_by_rank.get(rank) or []
        if not ports:
            return [cls._error_command(f"rootinfo 中未找到 rank {rank} 的端口信息")]
        tool_error = cls._ensure_tool(target, args, progress=progress)
        if tool_error:
            return [cls._error_command(tool_error)]
        return [
            f"{cls.TOOL_PATH} eye -i {udie} -s m{macro}d0 -n {cls.LANES}"
            for udie, macro in ports
        ]

    @staticmethod
    def _parse_snr_rows(block: str, macro: int) -> dict[int, int]:
        rows = {}
        for line in block.splitlines():
            match = _SNR_LINE_RE.search(line)
            if not match:
                continue
            if int(match.group("macro")) != int(macro):
                continue
            rows[int(match.group("lane"))] = int(match.group("snr"))
        return rows

    def analyze_log(self) -> bool:
        node_info = self._get_node_info()
        self.run_log.info(f"{self.CHECK_NAME} - {node_info}")
        marker_message = self._extract_error_marker()
        if marker_message is not None:
            self.run_log.fail(f"  [异常] {marker_message}")
            self.anomalies.append(marker_message)
            return False
        try:
            threshold = _resolve_snr_threshold(self.args, SNR_MIN_VALUE_NPU)
        except ValueError as exc:
            message = str(exc)
            self.run_log.fail(f"  [异常] {message}")
            self.anomalies.append(message)
            return False
        threshold_text = _threshold_text(threshold)

        blocks = self._extract_command_blocks(r"serdestool\.bin\s+eye\s+-i\s+\d+\s+-s\s+m\d+d0\s+-n\s+4")
        if not blocks:
            message = "未找到 serdestool eye SNR 查询结果"
            self.run_log.fail(message)
            self.anomalies.append(message)
            return False

        all_ok = True
        for cmd, block in blocks.items():
            match = _EYE_CMD_RE.search(cmd)
            if not match:
                continue
            udie = int(match.group("udie"))
            macro = int(match.group("macro"))
            lane_start = int(match.group("lane_start"))
            lanes = int(match.group("lanes"))
            values = self._parse_snr_rows(block, macro)
            label = f"udie{udie} macro{macro}"
            expected_lanes = range(lane_start, lane_start + lanes)
            missing = [lane for lane in expected_lanes if lane not in values]
            if missing:
                all_ok = False
                message = f"{label}: 未找到有效 SNR 数据 (缺少 lane {missing})"
                self.run_log.fail(f"    - {message}")
                self.anomalies.append(message)
                continue
            abnormal = [
                (lane, values[lane]) for lane in expected_lanes
                if values[lane] <= threshold
            ]
            if abnormal:
                all_ok = False
                detail = ", ".join(f"lane{lane}={value}" for lane, value in abnormal)
                message = f"{label}: SNR 未大于 {threshold_text}: {detail}"
                self.run_log.fail(f"    - {message}")
                self.anomalies.append(message)

        if all_ok:
            self.run_log.log(
                "PASS",
                f"  [正常] 所有 {len(blocks)} 个端口的 SNR 均大于 {threshold_text}",
            )
        return all_ok
