"""SQLite 连接、事务与初始化。

分层约定：
- ``get_connection()``  只建连接，不做任何写操作（只读命令用这个）
- ``transaction()``     唯一的事务边界，DAO 内部不再 commit
- ``init_db()``         建表 + 结构迁移（写操作，只用于需要写库的场景）

连接策略：每次调用返回独立连接（sqlite3.Row 行工厂、外键强开），
建表由 init_db 保证幂等（CREATE TABLE IF NOT EXISTS），随后按 user_version
执行 migrations 中的增量迁移，使旧库自动升级到当前结构。
"""

import os
import sqlite3
from contextlib import contextmanager
from pathlib import Path

from sprinkler.db.models import ALL_DDL
from sprinkler.db.migrations import apply_migrations, stamp_current, SCHEMA_VERSION

DB_DIR = Path(__file__).resolve().parent
DEFAULT_DB_PATH = DB_DIR / "sprinkler.db"

#: 数据库文件路径环境变量（优先级最高）
ENV_DB_PATH = "SPRINKLER_DB_PATH"

#: 锁等待毫秒数，避免并发写直接 database is locked
BUSY_TIMEOUT_MS = 5000


def resolve_db_path(db_path=None):
    """解析数据库文件路径。

    优先级：显式参数 > ``SPRINKLER_DB_PATH`` 环境变量 > ``DEFAULT_DB_PATH``。
    """
    if db_path:
        return Path(db_path).expanduser()
    env = os.environ.get(ENV_DB_PATH, "").strip()
    if env:
        return Path(env).expanduser()
    return DEFAULT_DB_PATH


def get_connection(db_path=None):
    """打开（或新建）SQLite 连接，不做任何建表/迁移写操作。

    :param db_path: 数据库文件路径；默认见 ``resolve_db_path``
    :return: sqlite3.Connection（Row 工厂、外键级联、busy_timeout 已设置）
    """
    conn = sqlite3.connect(str(resolve_db_path(db_path)), check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute(f"PRAGMA busy_timeout = {BUSY_TIMEOUT_MS}")
    return conn


@contextmanager
def transaction(conn):
    """显式事务边界。

    DAO 层不再自行 commit，所有写操作应由调用方用本上下文包裹：

        with transaction(conn):
            dao.create_cluster(conn, "c1")
            dao.create_cabinet(conn, cid, ...)

    使用 ``BEGIN IMMEDIATE`` 提前拿写锁，避免并发下升级锁失败。
    块内抛异常则整体回滚，库保持调用前状态。
    """
    # sqlite3 默认使用隐式事务，先结束可能存在的隐式事务再显式 BEGIN
    if conn.in_transaction:
        conn.commit()
    conn.execute("BEGIN IMMEDIATE")
    try:
        yield conn
    except BaseException:
        conn.rollback()
        raise
    else:
        conn.commit()


def ensure_schema(conn, db_path=None, fresh=None):
    """建表建索引并按需迁移，返回迁移结果。

    幂等：已是最新版本的库不做任何变更（不会产生备份）。

    :param fresh: 是否全新库；None 时按「库内尚无 user_version 标记且
                  不是 v1 旧结构」判断。注意不能用「文件是否存在」判断——
                  连接一打开文件就被创建了。
    """
    path = resolve_db_path(db_path)
    if fresh is None:
        fresh = not _has_legacy_blade(conn)
    conn.execute("PRAGMA journal_mode = WAL")
    for ddl in ALL_DDL:
        conn.execute(ddl)
    conn.commit()
    if fresh:
        stamp_current(conn)
        return {"from_version": SCHEMA_VERSION, "to_version": SCHEMA_VERSION,
                "migrated": [], "backup": None}
    return apply_migrations(conn, db_path=path)


def _has_legacy_blade(conn):
    """旧库判据：blade 表存在且缺 ubm_backend_ip（v1 特征）。"""
    cols = {row[1] for row in conn.execute("PRAGMA table_info(blade)")}
    return bool(cols) and "ubm_backend_ip" not in cols


def init_db(db_path=None, quiet=False):
    """初始化数据库：建库建表建索引（幂等）+ 结构迁移，返回连接。

    旧库（user_version < SCHEMA_VERSION）会先备份再升级；新建的空库直接按
    目标 DDL 建成并标记为当前版本。

    :param quiet: True 时不打印迁移提示（DB 层向 stdout 输出仅为 CLI 便利）
    """
    path = resolve_db_path(db_path)
    # 必须在打开连接之前判断，否则 sqlite3.connect 会先创建空文件
    fresh = not path.exists()
    conn = get_connection(db_path)
    try:
        result = ensure_schema(conn, db_path, fresh=fresh)
        if not quiet and result["migrated"]:
            suffix = f"（备份: {result['backup']}）" if result["backup"] else ""
            print(f"[db] schema v{result['from_version']} -> v{SCHEMA_VERSION}{suffix}")
        return conn
    except Exception:
        conn.close()
        raise
