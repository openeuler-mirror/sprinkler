"""5808 前台交换机 SNR 检查：仅检查 up 端口，要求各 lane SNR 大于阈值（默认 38W）。"""

import math

from sprinkler.auto.runtime.check.check_env import (
    EXPECTED_PORT_COUNT_5808,
    PAGINATION_OFF_5808,
    PORT_PREFIX_5808,
    SNR_MIN_VALUE_5808,
    parse_5808_port_status,
)
from sprinkler.auto.runtime.check.items.check_item_base import CheckItemBase


class CheckSnr5808(CheckItemBase):
    """SNR 状态检查：up 端口的各 lane SNR 必须大于阈值（默认 38W）。"""

    CHECK_NAME = "SNR状态检查({label})"

    @staticmethod
    def get_commands(chip_count: int = 0, slot_id: int = 0, **_kwargs) -> list[str]:
        return [PAGINATION_OFF_5808, "dis int b", "dis int hilink snr"]

    def _resolve_threshold(self) -> float:
        raw = getattr(self.args, "target", None)
        value = SNR_MIN_VALUE_5808 if raw is None else float(raw)
        if not math.isfinite(value) or value <= 0:
            raise ValueError("-target 必须是大于 0 的有限数")
        return value

    @staticmethod
    def _threshold_text(value: float) -> str:
        return f"{value / 10000:g}W({value:g})" if value >= 10000 else f"{value:g}"

    def analyze_log(self) -> bool:
        node_info = self._get_node_info()
        self.run_log.info(f"{self.CHECK_NAME} - {node_info}")
        try:
            threshold = self._resolve_threshold()
        except ValueError as exc:
            message = str(exc)
            self.run_log.fail(f"  [异常] {message}")
            self.anomalies.append(message)
            return False
        threshold_text = self._threshold_text(threshold)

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
