"""三级台账数据访问：cluster / cabinet / blade CRUD、级联删除、事务化覆盖导入。

所有函数接收 sqlite3.Connection（由 database.get_connection() 提供），
**不在本模块内 commit 或管理连接生命周期**——事务边界统一由调用方用
``database.transaction(conn)`` 控制，便于组合多步写入。
"""

from sprinkler.db.models import utcnow, DEVICE_TYPES, BLADE_FIELDS
from sprinkler.db.dao.base import (
    DbError, UniqueError, ClusterExistsError, NotFoundError, rows_to_dicts,
    translate_errors,
)


# ----------------------------- cluster -----------------------------

def list_clusters(conn):
    """集群列表；含各集群机柜计数，按更新时间倒序。"""
    rows = conn.execute(
        "SELECT c.id, c.name, c.description, c.created_at, c.updated_at, "
        "       COUNT(k.id) AS cabinet_count "
        "FROM cluster c LEFT JOIN cabinet k ON k.cluster_id = c.id "
        "GROUP BY c.id "
        "ORDER BY c.updated_at DESC, c.id DESC"
    ).fetchall()
    return rows_to_dicts(rows)


def get_cluster(conn, cluster_id):
    row = conn.execute("SELECT * FROM cluster WHERE id = ?", (cluster_id,)).fetchone()
    return dict(row) if row else None


def get_cluster_by_name(conn, name):
    row = conn.execute("SELECT * FROM cluster WHERE name = ?", (name,)).fetchone()
    return dict(row) if row else None


@translate_errors
def create_cluster(conn, name, description=""):
    now = utcnow()
    cur = conn.execute(
        "INSERT INTO cluster (name, description, created_at, updated_at) "
        "VALUES (?, ?, ?, ?)",
        (name, description, now, now),
    )
    return cur.lastrowid


@translate_errors
def update_cluster(conn, cluster_id, name=None, description=None):
    row = conn.execute("SELECT * FROM cluster WHERE id = ?", (cluster_id,)).fetchone()
    if not row:
        raise NotFoundError("cluster", cluster_id)
    new_name = row["name"] if name is None else name
    new_desc = row["description"] if description is None else description
    conn.execute(
        "UPDATE cluster SET name = ?, description = ?, updated_at = ? WHERE id = ?",
        (new_name, new_desc, utcnow(), cluster_id),
    )
    return get_cluster(conn, cluster_id)


def delete_cluster(conn, cluster_id):
    if not conn.execute("SELECT 1 FROM cluster WHERE id = ?", (cluster_id,)).fetchone():
        raise NotFoundError("cluster", cluster_id)
    conn.execute("DELETE FROM cluster WHERE id = ?", (cluster_id,))


# ----------------------------- cabinet -----------------------------

def list_cabinets(conn, cluster_id):
    rows = conn.execute(
        "SELECT * FROM cabinet WHERE cluster_id = ? ORDER BY order_index, id", (cluster_id,)
    ).fetchall()
    return rows_to_dicts(rows)


def get_cabinet(conn, cabinet_id):
    row = conn.execute("SELECT * FROM cabinet WHERE id = ?", (cabinet_id,)).fetchone()
    return dict(row) if row else None


def find_cabinets_by_name(conn, name, cluster_name=None):
    """按机柜名在全库范围内查找（机柜名在库内通常唯一）。

    :param name: 机柜名，如 ``C02-A04``
    :param cluster_name: 可选，指定集群名以消歧
    :return: list[dict{id, name, cluster_id, cluster_name, ca, superpod_id, ...}]
    """
    sql = (
        "SELECT k.*, c.name AS cluster_name FROM cabinet k "
        "JOIN cluster c ON c.id = k.cluster_id WHERE k.name = ?"
    )
    params = [name]
    if cluster_name:
        sql += " AND c.name = ?"
        params.append(cluster_name)
    sql += " ORDER BY c.id, k.order_index"
    return rows_to_dicts(conn.execute(sql, params).fetchall())


def get_blade_by_slot(conn, cabinet_id, slot):
    """按机柜 + 槽位取单块刀片；槽位大小写不敏感。"""
    row = conn.execute(
        "SELECT * FROM blade WHERE cabinet_id = ? AND lower(slot) = lower(?)",
        (cabinet_id, slot),
    ).fetchone()
    return dict(row) if row else None


@translate_errors
def create_cabinet(conn, cluster_id, name, superpod_id, ca, frame_num="", order_index=None):
    """新建机柜；``order_index`` 缺省时取同集群内 MAX+1，保持物理顺序。"""
    if order_index is None:
        order_index = conn.execute(
            "SELECT COALESCE(MAX(order_index), -1) + 1 FROM cabinet WHERE cluster_id = ?",
            (cluster_id,),
        ).fetchone()[0]
    cur = conn.execute(
        "INSERT INTO cabinet (cluster_id, name, superpod_id, ca, frame_num, order_index, created_at) "
        "VALUES (?, ?, ?, ?, ?, ?, ?)",
        (cluster_id, name, superpod_id, ca, frame_num, order_index, utcnow()),
    )
    return cur.lastrowid


@translate_errors
def update_cabinet(conn, cabinet_id, name=None, superpod_id=None, ca=None,
                   frame_num=None, order_index=None):
    row = conn.execute("SELECT * FROM cabinet WHERE id = ?", (cabinet_id,)).fetchone()
    if not row:
        raise NotFoundError("cabinet", cabinet_id)
    conn.execute(
        "UPDATE cabinet SET name = ?, superpod_id = ?, ca = ?, frame_num = ?, "
        "order_index = ? WHERE id = ?",
        (row["name"] if name is None else name,
         row["superpod_id"] if superpod_id is None else superpod_id,
         row["ca"] if ca is None else ca,
         row["frame_num"] if frame_num is None else frame_num,
         row["order_index"] if order_index is None else order_index,
         cabinet_id),
    )
    return get_cabinet(conn, cabinet_id)


def delete_cabinet(conn, cabinet_id):
    if not conn.execute("SELECT 1 FROM cabinet WHERE id = ?", (cabinet_id,)).fetchone():
        raise NotFoundError("cabinet", cabinet_id)
    conn.execute("DELETE FROM cabinet WHERE id = ?", (cabinet_id,))


# ----------------------------- blade -----------------------------

#: blade 表 INSERT 的列顺序（create_blade 与 import_cluster_tree 共用，
#: 避免两处各维护一份列清单导致增列时漏改）
_BLADE_INSERT_COLUMNS = (
    "cabinet_id", "slot", "board_type", "serial", "device_type", "is_server",
    "bmc_ip", "bmc_user", "bmc_password",
    "bmc_com_ip", "bmc_com_user", "bmc_com_password", "bmc_com_port",
    "ubm_frontend_ip", "ubm_frontend_user", "ubm_frontend_password",
    "ubm_backend_ip", "ubm_backend_user", "ubm_backend_password",
    "ubm_com_ip", "ubm_com_user", "ubm_com_password", "ubm_com_port",
    "ubm_chip_gen",
    "os_ip", "os_user", "os_password", "os_port", "os_type",
    "created_at", "updated_at",
)

_BLADE_INSERT_SQL = (
    f"INSERT INTO blade ({', '.join(_BLADE_INSERT_COLUMNS)}) "
    f"VALUES ({', '.join('?' * len(_BLADE_INSERT_COLUMNS))})"
)


def list_blades(conn, cabinet_id, device_type=None):
    """列出机柜刀片；槽位按「字母前缀 + 数字」自然排序（s1, s2, ..., s10）。

    纯字符串排序会得到 s1, s10, s2，故用 CAST(substr(slot,2)) 取数字部分。
    """
    sql = "SELECT * FROM blade WHERE cabinet_id = ?"
    params = [cabinet_id]
    if device_type:
        sql += " AND device_type = ?"
        params.append(device_type)
    sql += (" ORDER BY substr(slot, 1, 1), "
            "CAST(substr(slot, 2) AS INTEGER), slot")
    rows = conn.execute(sql, params).fetchall()
    return rows_to_dicts(rows)


def get_blade(conn, blade_id):
    row = conn.execute("SELECT * FROM blade WHERE id = ?", (blade_id,)).fetchone()
    return dict(row) if row else None


@translate_errors
def create_blade(conn, cabinet_id, slot, device_type, board_type="", serial="",
                 is_server=False, bmc_ip="", bmc_user="Administrator",
                 bmc_password="", bmc_com_ip="", bmc_com_user="",
                 bmc_com_password="", bmc_com_port=None,
                 ubm_frontend_ip="", ubm_frontend_user="", ubm_frontend_password="",
                 ubm_backend_ip="", ubm_backend_user="", ubm_backend_password="",
                 ubm_com_ip="", ubm_com_user="", ubm_com_password="", ubm_com_port=None,
                 ubm_chip_gen="",
                 os_ip="", os_user="root", os_password="", os_port=22, os_type="",
                 **deprecated):
    """新建刀片台账。

    ``ubm_ip`` / ``ubm_port`` 为已废弃别名（对应 ubm_backend_ip / ubm_com_port），
    保留一个版本以兼容外部调用方。
    """
    if deprecated.get("ubm_ip") is not None:
        ubm_backend_ip = deprecated.pop("ubm_ip")
    if deprecated.get("ubm_port") is not None:
        ubm_com_port = deprecated.pop("ubm_port")
    if deprecated:
        raise TypeError(f"create_blade() got unexpected keyword: {sorted(deprecated)}")
    if device_type not in DEVICE_TYPES:
        raise ValueError(f"非法 device_type: {device_type}")
    now = utcnow()
    cur = conn.execute(_BLADE_INSERT_SQL, (
        cabinet_id, slot, board_type, serial, device_type, 1 if is_server else 0,
        bmc_ip, bmc_user, bmc_password,
        bmc_com_ip, bmc_com_user, bmc_com_password, bmc_com_port,
        ubm_frontend_ip, ubm_frontend_user, ubm_frontend_password,
        ubm_backend_ip, ubm_backend_user, ubm_backend_password,
        ubm_com_ip, ubm_com_user, ubm_com_password, ubm_com_port, ubm_chip_gen,
        os_ip, os_user, os_password, os_port, os_type, now, now,
    ))
    return cur.lastrowid


@translate_errors
def update_blade(conn, blade_id, **fields):
    """按字段更新刀片台账；仅允许 BLADE_FIELDS 中除主外键与时间戳外的字段。

    显式传 ``None`` 视为「要写入 NULL」，未提及的字段保持原值。
    """
    row = conn.execute("SELECT * FROM blade WHERE id = ?", (blade_id,)).fetchone()
    if not row:
        raise NotFoundError("blade", blade_id)
    allowed = set(BLADE_FIELDS) - {"id", "cabinet_id", "created_at", "updated_at"}
    unknown = set(fields) - allowed
    if unknown:
        raise ValueError(f"非法 blade 字段: {sorted(unknown)}")
    if "device_type" in fields and fields["device_type"] not in DEVICE_TYPES:
        raise ValueError(f"非法 device_type: {fields['device_type']}")
    data = dict(row)
    for k, v in fields.items():
        data[k] = v
    data["is_server"] = 1 if data.get("is_server") else 0
    data["updated_at"] = utcnow()
    cols = [c for c in BLADE_FIELDS
            if c not in ("id", "cabinet_id", "slot", "created_at")]
    conn.execute(
        "UPDATE blade SET " + ", ".join(f"{c} = ?" for c in cols) + " WHERE id = ?",
        [data[c] for c in cols] + [blade_id],
    )
    return get_blade(conn, blade_id)


def delete_blade(conn, blade_id):
    if not conn.execute("SELECT 1 FROM blade WHERE id = ?", (blade_id,)).fetchone():
        raise NotFoundError("blade", blade_id)
    conn.execute("DELETE FROM blade WHERE id = ?", (blade_id,))


# ----------------------------- 事务化导入 -----------------------------


def _blade_values(cab_id, blade, now):
    """把 blade dict 展开为 INSERT 参数序列（缺省字段取 DDL 默认值语义）。"""
    is_server = blade.get("is_server")
    return (
        cab_id, blade["slot"], blade.get("board_type", ""), blade.get("serial", ""),
        blade["device_type"], 1 if is_server else 0,
        blade.get("bmc_ip", ""), blade.get("bmc_user", "Administrator"),
        blade.get("bmc_password", ""),
        blade.get("bmc_com_ip", ""), blade.get("bmc_com_user", ""),
        blade.get("bmc_com_password", ""), blade.get("bmc_com_port"),
        blade.get("ubm_frontend_ip", ""), blade.get("ubm_frontend_user", ""),
        blade.get("ubm_frontend_password", ""),
        # 兼容旧 key：ubm_ip -> ubm_backend_ip，ubm_port -> ubm_com_port
        blade.get("ubm_backend_ip", blade.get("ubm_ip", "")),
        blade.get("ubm_backend_user", ""), blade.get("ubm_backend_password", ""),
        blade.get("ubm_com_ip", ""), blade.get("ubm_com_user", ""),
        blade.get("ubm_com_password", ""),
        blade.get("ubm_com_port", blade.get("ubm_port")),
        blade.get("ubm_chip_gen", ""),
        blade.get("os_ip", ""), blade.get("os_user", "root"),
        blade.get("os_password", ""), blade.get("os_port", 22),
        blade.get("os_type", ""), now, now,
    )


@translate_errors
def import_cluster_tree(conn, cluster, cabinets, overwrite=False):
    """导入三级台账（集群 + 机柜 + 刀片），支持覆盖重建。

    事务：本函数自身也是「原子」的——内部用 database.transaction 包裹，
    中途任何异常都会整体回滚，不会留下孤儿 cluster/cabinet 行；
    ``overwrite=True`` 时旧集群的删除与新数据的写入在同一事务内，
    失败则旧台账完好无损。

    :param conn: 连接（由 database.init_db / get_connection 提供）
    :param cluster: dict{name, description}
    :param cabinets: list[dict{name, superpod_id, ca, frame_num?, order_index?, blades}]
    :param overwrite: True 时删除已存在同名集群旧链路并重建
    :return: dict{cluster_id, cluster, cabinets, blades}
    :raises ClusterExistsError: 集群名已存在且 overwrite=False
    """
    from sprinkler.db.database import transaction

    name = cluster["name"]
    with transaction(conn):
        existing = conn.execute(
            "SELECT id FROM cluster WHERE name = ?", (name,)
        ).fetchone()
        if existing:
            if not overwrite:
                raise ClusterExistsError(name)
            conn.execute("DELETE FROM cluster WHERE id = ?", (existing["id"],))

        now = utcnow()
        cluster_id = conn.execute(
            "INSERT INTO cluster (name, description, created_at, updated_at) "
            "VALUES (?, ?, ?, ?)",
            (cluster["name"], cluster.get("description", ""), now, now),
        ).lastrowid

        cabinet_count = 0
        blade_count = 0
        for i, cabinet in enumerate(cabinets):
            cab_id = conn.execute(
                "INSERT INTO cabinet (cluster_id, name, superpod_id, ca, frame_num, order_index, created_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?)",
                (cluster_id, cabinet["name"], cabinet["superpod_id"], cabinet["ca"],
                 cabinet.get("frame_num", ""), cabinet.get("order_index", i), now),
            ).lastrowid
            cabinet_count += 1
            for blade in cabinet.get("blades", []):
                conn.execute(_BLADE_INSERT_SQL, _blade_values(cab_id, blade, now))
                blade_count += 1

    return {
        "cluster_id": cluster_id,
        "cluster": 1,
        "cabinets": cabinet_count,
        "blades": blade_count,
    }


# ----------------------------- stats -----------------------------

def stats(conn):
    out = {}
    for table in ("cluster", "cabinet", "blade"):
        out[table] = conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
    out["blade_by_type"] = rows_to_dicts(
        conn.execute(
            "SELECT device_type, COUNT(*) AS n FROM blade GROUP BY device_type ORDER BY n DESC"
        ).fetchall()
    )
    return out
