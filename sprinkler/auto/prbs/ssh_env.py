"""PRBS 前置条件：确保 ``ssh root@npu<rank>`` 能免密登录 NPU OS。

免密由 ``sprinkler -no-pass`` 配置：生成 ``~/.ssh/id_ed25519_ipv6``，为每个
设备在 ``~/.ssh/config`` 写 ``Host npu<rank>`` 别名，并把公钥下发到 NPU OS。
后续 serdestool 命令都通过该别名执行，因此这里使用与实际执行一致的 ssh
参数探测：``BatchMode=yes`` + ``PasswordAuthentication=no``，禁止密码交互，
避免 PRBS 流程卡在密码输入而无人值守。
"""

from __future__ import annotations

import sys
from dataclasses import dataclass
from typing import List, Optional

from sprinkler.logging import Colors
from sprinkler.utils.ssh_probe import probe_many, probe_ssh

NPU_ALIAS_FORMAT = "npu{}"
DEFAULT_NPU_COUNT = 8
DEFAULT_PROBE_TIMEOUT = 5


@dataclass
class ProbeResult:
    """单张卡的免密探测结果。"""

    rank: int
    alias: str
    ok: bool
    reason: str = ""


def default_ranks() -> List[int]:
    """PRBS 覆盖的 NPU rank：优先取 host/device pair，缺失时按 8 卡兜底。"""
    try:
        from sprinkler.config.host_device_pairs import get_host_and_device_pairs
        ranks = sorted(get_host_and_device_pairs().keys())
    except Exception:
        ranks = []
    return ranks or list(range(DEFAULT_NPU_COUNT))


def probe_npu(rank: int, timeout: int = DEFAULT_PROBE_TIMEOUT) -> ProbeResult:
    """用仅密钥方式探测一次 ``ssh root@npu<rank> true``。"""
    alias = NPU_ALIAS_FORMAT.format(rank)
    ok, reason = probe_ssh(alias, timeout)
    return ProbeResult(rank, alias, ok, reason)


def check_no_pass(ranks: Optional[List[int]] = None,
                  timeout: int = DEFAULT_PROBE_TIMEOUT) -> List[ProbeResult]:
    """并行探测所有 rank，返回按 rank 排序的结果。"""
    ranks = list(ranks if ranks is not None else default_ranks())
    if not ranks:
        return []
    aliases = [NPU_ALIAS_FORMAT.format(rank) for rank in ranks]
    return [ProbeResult(rank, alias, ok, reason)
            for rank, (alias, ok, reason) in zip(ranks, probe_many(aliases, timeout))]


def ensure_no_pass(args=None, ranks: Optional[List[int]] = None,
                   timeout: int = DEFAULT_PROBE_TIMEOUT,
                   interactive: bool = True) -> bool:
    """确保所有目标 NPU 免密可用。

    探测失败且处于交互终端时，询问是否调用 ``sprinkler -no-pass`` 重新配置；
    配置完成后再次探测。返回最终是否全部通过。
    """
    results = check_no_pass(ranks, timeout)
    failed = _print_report(results)
    if not failed:
        return True

    if not (interactive and sys.stdin.isatty()):
        print(f"{Colors.YELLOW}请先执行: sprinkler -no-pass{Colors.RESET}")
        return False

    print(f"{Colors.YELLOW}注意: sprinkler -no-pass 会重新生成密钥并重写 ~/.ssh/config。"
          f"{Colors.RESET}")
    try:
        answer = input("是否立即配置免密？[y/N]: ").strip().lower()
    except (EOFError, KeyboardInterrupt):
        answer = ""
    if answer not in ("y", "yes"):
        print(f"{Colors.YELLOW}请先执行: sprinkler -no-pass{Colors.RESET}")
        return False

    from sprinkler.auto.base.no_pass import no_pass_check
    no_pass_check(args)

    print("重新探测 NPU 免密...")
    failed = _print_report(check_no_pass(ranks, timeout))
    return not failed


def _print_report(results: List[ProbeResult]) -> List[ProbeResult]:
    """打印探测结果，返回失败列表。"""
    failed = [item for item in results if not item.ok]
    if not failed:
        print(f"{Colors.GREEN}NPU 免密检查通过: {len(results)} 张卡均可 "
              f"ssh root@npu<rank> 登录{Colors.RESET}")
    else:
        print(f"{Colors.RED}NPU 免密检查失败: {len(failed)}/{len(results)} 张卡不可免密登录"
              f"{Colors.RESET}")
        for item in failed:
            print(f"  {item.alias}: {item.reason}")
    return failed
