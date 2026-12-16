"""升级功能 CLI 入口 —— 由 auto_exec() 调用。

命令分发：
- -upgrade-init  → scenario="initial"
- -upgrade-run   → scenario="daily"
- -upgrade-batch → scenario="batch"

目标由 ``-sp/-ca/-node/-ip`` 经 TargetContext 解析，固件包由文件系统目录扫描解析，
整个流程不读写任何数据库（一次性执行，任务状态只走 RunLog 与标准输出）。
"""

from sprinkler.arguments import get_args
from sprinkler.base.log import RunLog


def upgrade_exec() -> int:
    """升级功能 CLI 入口；无升级参数时返回 0。"""
    args = get_args()
    if not (getattr(args, "upgrade_init", False)
            or getattr(args, "upgrade_run", False)
            or getattr(args, "upgrade_batch", False)):
        return 0

    scenario = _detect_scenario(args)
    return _run_upgrade(args, scenario)


def _detect_scenario(args) -> str:
    if getattr(args, "upgrade_init", False):
        return "initial"
    if getattr(args, "upgrade_run", False):
        return "daily"
    return "batch"


def _run_upgrade(args, scenario: str) -> int:
    """统一升级执行入口。"""
    run_log = RunLog(args, default_check_id=f"upgrade_{scenario}")

    # 1. 解析目标
    targets = _resolve_targets(args, scenario, run_log)
    if not targets:
        print("未选择升级目标")
        return 1

    # 2. 解析固件包
    packages = _resolve_packages(args, scenario)
    if not packages:
        print("未指定固件包")
        return 1

    # 3. dry-run
    if getattr(args, "upgrade_dry_run", False):
        return _print_plan(targets, packages, scenario, args)

    # 4. 执行升级（纯内存编排，不写库）
    from sprinkler.checker.upgrade.orchestrator import UpgradeOrchestrator
    orchestrator = UpgradeOrchestrator(
        run_log=run_log,
        parallel=getattr(args, "parallel", 8),
    )
    results = orchestrator.run(
        targets, packages, scenario,
        strategy="auto",
        timeout=getattr(args, "upgrade_timeout", 1800),
    )

    # 5. 输出结果摘要
    succeeded = sum(1 for r in results if r.ok)
    failed = sum(1 for r in results if not r.ok)
    print(f"\n升级完成: 成功 {succeeded} / 失败 {failed} / 总计 {len(results)}")
    for r in results:
        status = "✅" if r.ok else "❌"
        ver = f" {r.version_before}→{r.version_after}" if r.version_after else ""
        print(f"  {status} [{r.host}] {r.component} via {r.channel}{ver}"
              + (f" — {r.error}" if r.error else ""))

    return 1 if failed else 0


def _resolve_targets(args, scenario: str, run_log) -> list:
    """解析升级目标列表。

    目标统一由 ``-sp/-ca/-node/-ip`` 经 TargetContext 解析（复用现有逻辑）。
    """
    from sprinkler.connect.targets import TargetContext
    target_ctx = TargetContext(args)
    # 批量场景默认查询 cpu_bmc + npu_bmc
    target_types = ["cpu_bmc", "npu_bmc", "roce_bmc"]
    try:
        return target_ctx.get_targets_by_types(target_types)
    except (ValueError, FileNotFoundError):
        try:
            return target_ctx.get_targets("cpu_bmc")
        except (ValueError, FileNotFoundError):
            return []


def _parse_components(args) -> list:
    components_str = getattr(args, "upgrade_components", "") or ""
    if components_str:
        return [c.strip() for c in components_str.split(",") if c.strip()]
    return ["ibmc", "bios", "cpld", "npu_firmware"]


def _resolve_packages(args, scenario: str) -> dict:
    """解析固件包映射 {component: path}。

    固件包只从文件系统扫描：
    1. ``-upgrade-firmware-dir`` 显式指定时为扫描根目录；
    2. 否则扫描 ``FIRMWARE_DIR``（sprinkler/checker/upgrade/firmware/）。

    每个组件优先取 ``<root>/<component>/`` 下的文件，未命中再匹配
    ``<root>/`` 下文件名包含组件名的文件；都找不到则跳过该组件。
    """
    from sprinkler.checker.upgrade.firmware_repo import FIRMWARE_DIR, resolve_packages

    components = _parse_components(args)
    root = getattr(args, "upgrade_firmware_dir", None) or FIRMWARE_DIR
    return resolve_packages(root, components)


def _print_plan(targets, packages, scenario: str, args) -> int:
    """打印升级计划（dry-run）。"""
    print("=== 升级计划 (dry-run) ===")
    print(f"场景: {scenario}")
    print(f"目标数: {len(targets)}")
    print(f"固件包: {len(packages)} 个组件")
    for comp, path in packages.items():
        print(f"  {comp}: {path}")
    print("\n目标列表:")
    for t in targets:
        host = getattr(t, "host", "") or str(t.get("host", ""))
        kind = (getattr(t, "meta", {}) or {}).get("kind", "")
        print(f"  {host} ({kind})")
    return 0
