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


def _has_table(conn, table):
    return conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,)
    ).fetchone() is not None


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
        # 旧 ubm_port -> ubm_com_port（先改名，再清洗历史 bug 写入的假 22）
        if "ubm_port" in cols and "ubm_com_port" not in cols:
            conn.execute("ALTER TABLE blade RENAME COLUMN ubm_port TO ubm_com_port")
        if "ubm_com_port" in _columns(conn, "blade"):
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

    ``user_version`` 为 0 时无法区分「全新空库」与「v1 旧库」，用 blade 表是否存在判断：
    表存在说明是 v1 旧库，否则视为全新库（直接按目标 DDL 建表，无需迁移）。
    """
    version = conn.execute("PRAGMA user_version").fetchone()[0]
    if version:
        return version
    if _has_table(conn, "blade"):
        return 1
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
