"""SQLite schema 版本管理与迁移。

机制：用 ``PRAGMA user_version`` 记录当前结构版本，``init_db`` 在 DDL 之后调用
``apply_migrations``，按版本逐级执行增量语句。

版本历史：
- v1：初始结构（cluster/cabinet/blade + 升级三表），``blade`` 含 ``ubm_ip``/``ubm_port``
- v2：``blade`` 拆分 UBM 接入面（前台/后台/串口）+ BMC 串口，删除 ``ubm_ip``，
      ``ubm_port`` 重命名为 ``ubm_com_port``
"""

import shutil
import sqlite3
from datetime import datetime
from pathlib import Path

#: 当前目标结构版本
SCHEMA_VERSION = 2

#: 迁移前自动备份的保留份数
BACKUP_KEEP = 3


def _backup(conn, db_path, from_version):
    """把库文件复制为 ``<name>.bak.v<from>_<时间戳>``，并清理超出保留份数的旧备份。"""
    if not db_path:
        return None
    path = Path(db_path)
    if not path.exists():
        return None
    backup_dir = path.parent / "backup"
    backup_dir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    dst = backup_dir / f"{path.stem}.bak.v{from_version}_{stamp}.db"
    # 同一秒内多次迁移：追加序号避免覆盖已有备份
    seq = 1
    while dst.exists():
        dst = backup_dir / f"{path.stem}.bak.v{from_version}_{stamp}_{seq}.db"
        seq += 1

    # 用 SQLite 在线备份 API，保证 WAL 中未 checkpoint 的数据也被一致地写入
    dest = sqlite3.connect(str(dst))
    try:
        conn.backup(dest)
    finally:
        dest.close()

    _prune_backups(backup_dir, path.stem, from_version)
    return dst


def _prune_backups(backup_dir, stem, from_version):
    """仅保留该版本号的最近 BACKUP_KEEP 份。"""
    pattern = f"{stem}.bak.v{from_version}_*.db"
    files = sorted(backup_dir.glob(pattern), key=lambda p: p.stat().st_mtime, reverse=True)
    for stale in files[BACKUP_KEEP:]:
        try:
            stale.unlink()
        except OSError:
            pass


def _columns(conn, table):
    return {row[1] for row in conn.execute(f"PRAGMA table_info({table})")}


def has_legacy_blade(conn):
    """是否 v1 旧结构：``blade`` 表存在且缺 ``ubm_backend_ip`` 列。

    这是判断 v1 的唯一可靠依据——只看 ``user_version`` 或「blade 表是否存在」
    都会把 v2 结构的库（DDL 已提交但 ``stamp_current`` 未完成的崩溃窗口，
    或 user_version 被人为清零）误判为 v1，从而重跑迁移、把合法的
    ``ubm_com_port=22`` 当成脏数据清空。
    """
    cols = _columns(conn, "blade")
    return bool(cols) and "ubm_backend_ip" not in cols


def _add_columns(conn, table, columns):
    """逐列 ADD COLUMN；已存在的列跳过（幂等）。"""
    existing = _columns(conn, table)
    for name, ddl in columns:
        if name not in existing:
            conn.execute(f"ALTER TABLE {table} ADD COLUMN {name} {ddl}")


def _migrate_v1_to_v2(conn):
    """v1 -> v2：blade 增加 UBM 前台/后台/串口与 BMC 串口共 15 列。

    - ``ubm_ip``      -> 数据搬到 ``ubm_backend_ip`` 后删除
    - ``ubm_port``    -> 重命名为 ``ubm_com_port``（同时清洗历史脏值 22）
    """
    conn.execute("PRAGMA foreign_keys = OFF")
    try:
        conn.execute("BEGIN IMMEDIATE")

        _add_columns(conn, "blade", [
            ("bmc_com_ip", "TEXT DEFAULT ''"),
            ("bmc_com_user", "TEXT DEFAULT ''"),
            ("bmc_com_password", "TEXT DEFAULT ''"),
            ("bmc_com_port", "INTEGER"),
            ("ubm_frontend_ip", "TEXT DEFAULT ''"),
            ("ubm_frontend_user", "TEXT DEFAULT ''"),
            ("ubm_frontend_password", "TEXT DEFAULT ''"),
            ("ubm_backend_ip", "TEXT DEFAULT ''"),
            ("ubm_backend_user", "TEXT DEFAULT ''"),
            ("ubm_backend_password", "TEXT DEFAULT ''"),
            ("ubm_com_ip", "TEXT DEFAULT ''"),
            ("ubm_com_user", "TEXT DEFAULT ''"),
            ("ubm_com_password", "TEXT DEFAULT ''"),
            ("ubm_chip_gen", "TEXT DEFAULT ''"),
        ])

        cols = _columns(conn, "blade")
        # 旧 ubm_ip -> ubm_backend_ip
        if "ubm_ip" in cols:
            conn.execute(
                "UPDATE blade SET ubm_backend_ip = COALESCE(ubm_ip, '') "
                "WHERE COALESCE(ubm_backend_ip, '') = ''"
            )
        # 旧 ubm_port -> ubm_com_port
        # 清洗历史 bug 写入的假 22 只在"确实发生过重命名"时执行一次，
        # 不做无条件全表扫描——否则迁移重跑会把合法的 22 端口也清掉。
        if "ubm_port" in cols and "ubm_com_port" not in cols:
            conn.execute("ALTER TABLE blade RENAME COLUMN ubm_port TO ubm_com_port")
            conn.execute("UPDATE blade SET ubm_com_port = NULL WHERE ubm_com_port = 22")
        # 删除旧列
        if "ubm_ip" in _columns(conn, "blade"):
            conn.execute("ALTER TABLE blade DROP COLUMN ubm_ip")

        conn.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.execute("PRAGMA foreign_keys = ON")


#: 版本 -> 迁移函数；键为目标版本号
MIGRATIONS = {
    2: _migrate_v1_to_v2,
}


def detect_version(conn):
    """推断当前结构版本。

    判定顺序：

    1. ``blade`` 表存在但缺 ``ubm_backend_ip`` —— 确定为 v1 旧库，
       v1->v2 迁移确实需要执行；
    2. 否则若 ``blade`` 表存在且已含新结构特征 —— 结构已是最新，
       无论 ``user_version`` 是多少（崩溃窗口留下 0、人为清零、历史遗留）
       都按当前版本处理，绝不重跑迁移；
    3. ``user_version`` 非 0 且没有 blade 表 —— 采信该版本号；
    4. 其余（空库）——按当前版本。

    不能退化成「user_version=0 + blade 表存在即 v1」：v2 结构 + ``user_version=0``
    也满足该条件，会重跑 v1->v2 迁移并把合法的 ``ubm_com_port=22`` 清成 NULL。
    """
    version = conn.execute("PRAGMA user_version").fetchone()[0]
    cols = _columns(conn, "blade")
    if cols:
        return 1 if "ubm_backend_ip" not in cols else SCHEMA_VERSION
    if version:
        return version
    return SCHEMA_VERSION


def apply_migrations(conn, db_path=None):
    """把库升级到 SCHEMA_VERSION。

    :param conn: sqlite3.Connection（已建表）
    :param db_path: 库文件路径，用于迁移前备份；None 则跳过备份
    :return: dict{from_version, to_version, migrated: list[int], backup: Path|None}
    """
    start = detect_version(conn)
    result = {"from_version": start, "to_version": start, "migrated": [], "backup": None}
    if start >= SCHEMA_VERSION:
        return result

    backup = _backup(conn, db_path, start)
    result["backup"] = backup

    version = start
    while version < SCHEMA_VERSION:
        target = version + 1
        migrate = MIGRATIONS.get(target)
        if migrate is None:
            conn.execute(f"PRAGMA user_version = {target}")
            conn.commit()
        else:
            migrate(conn)
        result["migrated"].append(target)
        version = target

    result["to_version"] = version
    return result


def stamp_current(conn):
    """把全新库标记为当前版本（建表后调用）。"""
    conn.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")
    conn.commit()
