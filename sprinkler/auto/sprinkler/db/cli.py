"""数据库 CLI：导入 / 统计 / 列表 / 机柜与刀片查询。

命令入口由 run.py 调用 db_exec()，参数见 arguments.py 的 add_db。
所有 DB 异常统一由 ``except dao.DbError`` 捕获并转为友好提示，不打印 Python 堆栈。
"""

import sys
from pathlib import Path

from sprinkler.db import dao
from sprinkler.db.database import init_db, resolve_db_path
from sprinkler.db.importer import import_superpod, format_import_result
from sprinkler.utils.utils import default_config_dir


def _default_xlsx(sp):
    """默认台账路径与 ``-superpod-conf`` 生成的目录保持一致。"""
    return default_config_dir() / f"superpod_{sp}.xlsx"


def db_exec():
    """run.py dispatcher 回调：根据 arguments 执行数据库操作。"""
    args = get_args_ns()
    if not (args.db_import or args.db_stats or args.db_list
            or args.db_cab or args.db_blade):
        return

    conn = None
    try:
        conn = init_db()

        if args.db_import:
            _run_import(args)

        if args.db_stats:
            _run_stats(conn)

        if args.db_list:
            _run_list(conn)

        if args.db_cab or args.db_blade:
            _run_cab(conn, args)
    except dao.DbError as exc:
        print(f"数据库错误: {exc}")
        sys.exit(1)
    finally:
        if conn is not None:
            conn.close()


# ----------------------------- -db-import -----------------------------

def _run_import(args):
    sp = (args.sp or "").strip().lower()
    if sp and not _is_sp(sp):
        print(f"无效超节点编号: {sp}，请输入 0-9/a-f 单字符")
        sys.exit(1)
    xlsx = Path(args.db_xlsx).expanduser() if args.db_xlsx else _default_xlsx(sp)
    if not xlsx.exists():
        print(f"Excel 文件不存在: {xlsx}")
        if not args.db_xlsx:
            print("  可先执行 `sprinkler -superpod-conf` 生成，或用 -db-xlsx 指定路径")
            print(f"  当前数据库位置: {resolve_db_path()}")
        sys.exit(1)
    res = import_superpod(xlsx, sp=sp, overwrite=args.db_overwrite,
                          cluster_name=args.db_name)
    print(format_import_result(res))
    if not res.get("success"):
        sys.exit(1)


# ----------------------------- 只读命令 -----------------------------

def _run_stats(conn):
    stat = dao.stats(conn)
    print(f"cluster={stat['cluster']} cabinet={stat['cabinet']} blade={stat['blade']}")
    for row in stat["blade_by_type"]:
        print(f"  blade[{row['device_type']}] = {row['n']}")


def _run_list(conn):
    rows = dao.list_clusters(conn)
    print(f"集群总数: {len(rows)}")
    for r in rows:
        print(f"  id={r['id']} name={r['name']!r} 机柜数={r['cabinet_count']} "
              f"created={r['created_at']} updated={r['updated_at']}")


def _run_cab(conn, args):
    """机柜刀片列表；``-db-blade`` 给了槽位时改显示单块刀片全字段。"""
    cabinet_name = args.db_cab
    if not cabinet_name:
        print("需要 -db-cab 指定机柜名，例如 -db-cab C02-A04 -db-blade s31")
        sys.exit(1)

    # 机柜名在库内通常唯一，默认全库搜索；-sp/-db-name 用于消歧
    cluster_name = args.db_name or (f"superpod_{args.sp.strip().lower()}"
                                    if (args.sp or "").strip() else None)
    cabinets = dao.find_cabinets_by_name(conn, cabinet_name, cluster_name)
    if not cabinets:
        scope = f"集群 {cluster_name} 中" if cluster_name else ""
        print(f"机柜不存在: {scope}{cabinet_name}")
        sys.exit(1)
    if len(cabinets) > 1:
        names = "、".join(sorted({c["cluster_name"] for c in cabinets}))
        print(f"机柜 {cabinet_name} 在多个集群中存在（{names}），请用 -sp 或 -db-name 指定")
        sys.exit(1)

    cabinet = cabinets[0]
    if args.db_blade:
        _show_blade(conn, cabinet, args.db_blade)
    else:
        _show_blades(conn, cabinet)


def _show_blades(conn, cabinet):
    blades = dao.list_blades(conn, cabinet["id"])
    print(f"机柜 {cabinet['name']} (ca={cabinet['ca']}, sp={cabinet['superpod_id']}, "
          f"集群={cabinet['cluster_name']}) 刀片列表({len(blades)}):")
    for b in blades:
        print(f"  slot={b['slot']:<5} {b['device_type']:<4} board={b['board_type']:<22} "
              f"bmc={_mask(b['bmc_ip'])} "
              f"ubm后={_mask(b['ubm_backend_ip'])} "
              f"ubm前={_mask(b['ubm_frontend_ip'])} "
              f"ub串={_endpoint(b['ubm_com_ip'], b['ubm_com_port'])} "
              f"bm串={_endpoint(b['bmc_com_ip'], b['bmc_com_port'])} "
              f"os={_mask(b['os_ip'])}")
    print("  提示: 用 -db-blade <slot> 查看单块刀片的全部字段")


#: -db-blade 展示的字段分组（顺序即输出顺序）
_BLADE_SECTIONS = (
    ("基本信息", (("slot", "槽位"), ("device_type", "设备类型"),
                  ("board_type", "板型"), ("serial", "序列号"),
                  ("is_server", "是否整机"), ("ubm_chip_gen", "芯片代号"))),
    ("BMC 网口", (("bmc_ip", "IP"), ("bmc_user", "账号"), ("bmc_password", "密码"))),
    ("BMC 串口", (("bmc_com_ip", "IP"), ("bmc_com_port", "端口"),
                  ("bmc_com_user", "账号"), ("bmc_com_password", "密码"))),
    ("UBM 前台", (("ubm_frontend_ip", "IP"), ("ubm_frontend_user", "账号"),
                  ("ubm_frontend_password", "密码"))),
    ("UBM 后台", (("ubm_backend_ip", "IP"), ("ubm_backend_user", "账号"),
                  ("ubm_backend_password", "密码"))),
    ("UBM 串口", (("ubm_com_ip", "IP"), ("ubm_com_port", "端口"),
                  ("ubm_com_user", "账号"), ("ubm_com_password", "密码"))),
    ("OS", (("os_ip", "IP"), ("os_port", "端口"), ("os_user", "账号"),
            ("os_password", "密码"), ("os_type", "类型"))),
    ("时间戳", (("created_at", "创建"), ("updated_at", "更新"))),
)


def _show_blade(conn, cabinet, slot):
    blade = dao.get_blade_by_slot(conn, cabinet["id"], slot)
    if not blade:
        print(f"机柜 {cabinet['name']} 中不存在槽位: {slot}")
        available = [b["slot"] for b in dao.list_blades(conn, cabinet["id"])]
        if available:
            print(f"  可选槽位: {', '.join(available)}")
        sys.exit(1)

    print(f"机柜 {cabinet['name']} (ca={cabinet['ca']}, sp={cabinet['superpod_id']}, "
          f"集群={cabinet['cluster_name']}) 槽位 {blade['slot']}:")
    for title, fields in _BLADE_SECTIONS:
        rows = []
        for key, label in fields:
            value = blade.get(key)
            if key == "is_server":
                value = "是" if value else "否"
            rows.append((label, _display(key, value)))
        print(f"  [{title}]")
        for label, value in rows:
            print(f"    {label:<6} {value}")


def _display(key, value):
    """字段展示：空值显示 '-', 密码脱敏，端口无值显示 '-'。"""
    if key.endswith("_password"):
        text = str(value or "")
        return "******" if text else "-"
    if value is None or text_or_empty(value) == "":
        return "-"
    return str(value)


def text_or_empty(value):
    return "" if value is None else str(value).strip()


def _mask(value):
    """空值显示为 '-'，有值原样显示（地址不是敏感信息）。"""
    text = text_or_empty(value)
    return text or "-"


def _endpoint(host, port):
    host_text = text_or_empty(host)
    if not host_text:
        return "-"
    return f"{host_text}:{port if port is not None else '-'}"


def _is_sp(sp):
    return len(sp) == 1 and sp in "0123456789abcdef"


def get_args_ns():
    from sprinkler.arguments import get_args
    return get_args()
