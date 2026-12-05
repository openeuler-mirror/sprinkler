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
from sprinkler.db.migrations import (
    apply_migrations, has_legacy_blade, stamp_current, SCHEMA_VERSION,
)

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


#: 记录各连接事务嵌套深度的表。
#: sqlite3.Connection 不允许设置自定义属性，故用 id(conn) 作键的外部字典；
#: 连接关闭后条目会失效，深度为 0 时即时清除，不会长期驻留。
_TX_DEPTH = {}


@contextmanager
def transaction(conn):
    """显式事务边界，**可重入**。

    最外层使用 ``BEGIN IMMEDIATE`` 提前拿写锁，避免并发升级锁失败；
    嵌套层使用 ``SAVEPOINT``，内层失败只回滚到自己的保存点，外层不受影响。

        with transaction(conn):            # 外层：BEGIN IMMEDIATE
            dao.create_cluster(conn, "c1")
            with transaction(conn):        # 内层：SAVEPOINT
                dao.import_cluster_tree(conn, ...)
            # 内层已 RELEASE，但仍在外层事务内
        # 外层 commit，两者一起生效

    任一层抛异常：
    - 内层 -> ``ROLLBACK TO`` 自己的 SAVEPOINT 后重抛，外层可选择继续或整体回滚；
    - 最外层 -> ``rollback()``，整条事务链一起撤销。

    实现要点：不能用 ``if conn.in_transaction: conn.commit()`` 来「清理隐式事务」——
    外层显式事务同样让 ``in_transaction`` 为 True，那样会把外层已做的写操作
    提前提交掉，破坏外层原子性。
    """
    key = id(conn)
    depth = _TX_DEPTH.get(key, 0)
    savepoint = f"sp_{depth}" if depth else None

    if savepoint is None:
        # 深度为 0 说明本层不是嵌套，可能残留前一个裸写语句留下的 sqlite3
        # 隐式事务（例如直接 conn.execute("INSERT ...") 未 commit）。
        # 这里可以安全地提交它——它不是本上下文开启的显式事务，
        # 真正的外层显式事务会让 depth > 0，走下面的 SAVEPOINT 分支。
        if conn.in_transaction:
            conn.commit()
        conn.execute("BEGIN IMMEDIATE")
    else:
        conn.execute(f"SAVEPOINT {savepoint}")
    _TX_DEPTH[key] = depth + 1

    try:
        yield conn
    except BaseException:
        if savepoint is None:
            conn.rollback()
        else:
            # 内层失败：撤销到保存点，让外层可以决定继续还是放弃
            conn.execute(f"ROLLBACK TO {savepoint}")
            conn.execute(f"RELEASE {savepoint}")
        raise
    else:
        if savepoint is None:
            conn.commit()
        else:
            conn.execute(f"RELEASE {savepoint}")
    finally:
        if depth:
            _TX_DEPTH[key] = depth
        else:
            _TX_DEPTH.pop(key, None)


def ensure_schema(conn, db_path=None, fresh=None):
    """建表建索引并按需迁移，返回迁移结果。

    幂等：已是最新版本的库不做任何变更（不会产生备份）。

    :param fresh: 是否全新库（直接用目标 DDL 建表并标记为当前版本）。
                  None 时按**库内实际内容**判断：只有 v1 旧结构才需要迁移，
                  其余情况（空库、v2 结构、user_version 被清零的 v2 结构）
                  都按当前版本补 stamp，绝不重跑迁移。
    """
    path = resolve_db_path(db_path)
    if fresh is None:
        fresh = not has_legacy_blade(conn)
    conn.execute("PRAGMA journal_mode = WAL")
    for ddl in ALL_DDL:
        conn.execute(ddl)
    conn.commit()
    if fresh:
        stamp_current(conn)
        return {"from_version": SCHEMA_VERSION, "to_version": SCHEMA_VERSION,
                "migrated": [], "backup": None}
    return apply_migrations(conn, db_path=path)


def init_db(db_path=None, quiet=False):
    """初始化数据库：建库建表建索引（幂等）+ 结构迁移，返回连接。

    只有 v1 旧库会先备份再升级；空库、已有 v2 结构的库都直接标记为当前版本。

    :param quiet: True 时不打印迁移提示（DB 层向 stdout 输出仅为 CLI 便利）
    """
    conn = get_connection(db_path)
    try:
        result = ensure_schema(conn, db_path)
        if not quiet and result["migrated"]:
            suffix = f"（备份: {result['backup']}）" if result["backup"] else ""
            print(f"[db] schema v{result['from_version']} -> v{SCHEMA_VERSION}{suffix}")
        return conn
    except Exception:
        conn.close()
        raise
