"""DAO 共享基础设施：异常类 + 行转换工具 + SQLite 错误翻译。

所有领域 DAO（ledger / upgrade）均依赖此模块的异常类、rows_to_dicts
和 ``translate_errors`` 装饰器。

事务约定：DAO 函数**不自行 commit**，由调用方用
``sprinkler.db.database.transaction(conn)`` 包裹；单条写操作的 CLI 场景
可直接依赖 sqlite3 的隐式事务（连接关闭/下一条语句前自动提交）。
"""

import functools
import sqlite3


class DbError(Exception):
    """数据库层业务异常基类。"""


class UniqueError(DbError):
    def __init__(self, table, field, value=None):
        self.table = table
        self.field = field
        self.value = value
        detail = f": {value}" if value is not None else ""
        super().__init__(f"{table}.{field} 已存在{detail}")


class ClusterExistsError(DbError):
    def __init__(self, name):
        self.name = name
        super().__init__(f"集群已存在: {name}（可指定 overwrite=True 覆盖重建）")


class NotFoundError(DbError):
    def __init__(self, table, obj_id):
        self.table = table
        self.obj_id = obj_id
        super().__init__(f"{table} 不存在: id={obj_id}")


class ConstraintError(DbError):
    """外键/CHECK 等约束失败。"""


#: UNIQUE 约束标识 -> (table, field)
_UNIQUE_MAP = {
    "cluster.name": ("cluster", "name"),
    "cabinet.cluster_id, cabinet.name": ("cabinet", "name"),
    "blade.cabinet_id, blade.slot": ("blade", "slot"),
    "firmware_package.name, firmware_package.version": ("firmware_package", "version"),
}


def translate_errors(func):
    """把 sqlite3 的约束异常翻译成领域异常，避免上层看到 Python 堆栈。"""

    @functools.wraps(func)
    def wrapper(*args, **kwargs):
        try:
            return func(*args, **kwargs)
        except sqlite3.IntegrityError as exc:
            message = str(exc)
            if "UNIQUE constraint failed" in message:
                key = message.split("UNIQUE constraint failed:", 1)[-1].strip()
                table, field = _UNIQUE_MAP.get(key, (key, "?"))
                raise UniqueError(table, field) from exc
            if "FOREIGN KEY constraint failed" in message:
                raise ConstraintError("关联记录不存在，请先创建上级记录") from exc
            if "CHECK constraint failed" in message:
                raise ConstraintError(f"字段取值非法: {message}") from exc
            raise ConstraintError(message) from exc
        except sqlite3.OperationalError as exc:
            raise DbError(f"数据库操作失败: {exc}") from exc

    return wrapper


def rows_to_dicts(rows):
    """将 sqlite3.Row 列表转为 dict 列表。"""
    return [dict(r) for r in rows]
