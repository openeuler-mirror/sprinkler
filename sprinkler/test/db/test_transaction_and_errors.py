"""架构改进回归测试：事务原子性、异常翻译、排序与默认值。

覆盖 P0（事务边界 / 异常契约）与 P2（排序 / order_index / device_type 校验）。
"""

import sqlite3

import pytest

from sprinkler.db.database import init_db, transaction, get_connection
from sprinkler.db.dao import ledger, upgrade
from sprinkler.db.dao.base import (
    DbError, UniqueError, NotFoundError, ConstraintError, translate_errors,
)


@pytest.fixture()
def conn(tmp_path):
    connection = init_db(str(tmp_path / "t.db"))
    yield connection
    connection.close()

# ----------------------------- P0：事务原子性 -----------------------------

def test_import_failure_leaves_no_orphan_rows(conn):
    """中途失败时 cluster/cabinet/blade 行数必须保持不变。

    失败源：同机柜内重复槽位触发 UNIQUE(cabinet_id, slot)。
    """
    cabinets = [{"name": "CAB1", "superpod_id": "0", "ca": "0",
                 "blades": [{"slot": "s1", "device_type": "cpu"},
                            {"slot": "s1", "device_type": "npu"}]}]
    before = ledger.stats(conn)
    with pytest.raises(DbError):
        ledger.import_cluster_tree(conn, {"name": "sp0"}, cabinets)
    after = ledger.stats(conn)
    assert after["cluster"] == before["cluster"]
    assert after["cabinet"] == before["cabinet"]
    assert after["blade"] == before["blade"]


def test_overwrite_failure_keeps_old_tree(conn):
    """overwrite 失败时旧集群的机柜/刀片不能被删掉。"""
    good = [{"name": "CAB1", "superpod_id": "0", "ca": "0",
             "blades": [{"slot": "s1", "device_type": "cpu"}]}]
    ledger.import_cluster_tree(conn, {"name": "sp0"}, good)
    before = ledger.stats(conn)
    old_cluster = ledger.get_cluster_by_name(conn, "sp0")

    bad = [{"name": "CAB1", "superpod_id": "0", "ca": "0",
            "blades": [{"slot": "s9", "device_type": "cpu"},
                       {"slot": "s9", "device_type": "cpu"}]}]
    with pytest.raises(DbError):
        ledger.import_cluster_tree(conn, {"name": "sp0"}, bad, overwrite=True)

    after = ledger.stats(conn)
    assert after == before
    still = ledger.get_cluster_by_name(conn, "sp0")
    assert still is not None
    assert still["id"] == old_cluster["id"]


def test_transaction_rolls_back_on_error(conn):
    before = ledger.stats(conn)
    with pytest.raises(RuntimeError):
        with transaction(conn):
            ledger.create_cluster(conn, "c1")
            raise RuntimeError("boom")
    assert ledger.stats(conn) == before


def test_transaction_commits_on_success(conn):
    with transaction(conn):
        cid = ledger.create_cluster(conn, "c1")
        ledger.create_cabinet(conn, cid, "CAB", "0", "0")
    assert ledger.get_cluster_by_name(conn, "c1") is not None
    assert ledger.stats(conn)["cabinet"] == 1


def test_transaction_nested_safe(conn):
    """连续两次 transaction 不应因残留隐式事务而报错。"""
    with transaction(conn):
        ledger.create_cluster(conn, "c1")
    with transaction(conn):
        ledger.create_cluster(conn, "c2")
    assert ledger.stats(conn)["cluster"] == 2


# ----------------------------- P0：异常翻译 -----------------------------

def test_duplicate_cluster_raises_unique_error(conn):
    with transaction(conn):
        ledger.create_cluster(conn, "dup")
    with pytest.raises(UniqueError) as exc:
        with transaction(conn):
            ledger.create_cluster(conn, "dup")
    assert exc.value.table == "cluster"
    assert exc.value.field == "name"
    assert isinstance(exc.value, DbError)


def test_duplicate_slot_raises_unique_error(conn):
    with transaction(conn):
        cid = ledger.create_cluster(conn, "c")
        kid = ledger.create_cabinet(conn, cid, "CAB", "0", "0")
        ledger.create_blade(conn, kid, "s1", "cpu")
    with pytest.raises(UniqueError) as exc:
        with transaction(conn):
            ledger.create_blade(conn, kid, "s1", "cpu")
    assert exc.value.table == "blade"
    assert exc.value.field == "slot"


def test_missing_cluster_raises_not_found(conn):
    with pytest.raises(NotFoundError):
        upgrade.create_upgrade_task(conn, "t", "daily", cluster_id=999)


def test_translate_errors_does_not_wrap_business_errors():
    @translate_errors
    def raises_value_error():
        raise ValueError("非法 device_type")

    with pytest.raises(ValueError):
        raises_value_error()


# ----------------------------- P2：排序 / 默认值 -----------------------------

def test_list_blades_sorts_numerically(conn):
    with transaction(conn):
        cid = ledger.create_cluster(conn, "c")
        kid = ledger.create_cabinet(conn, cid, "CAB", "0", "0")
        for slot in ("s1", "s10", "s2", "b2", "b1"):
            ledger.create_blade(conn, kid, slot, "cpu")
    slots = [b["slot"] for b in ledger.list_blades(conn, kid)]
    assert slots == ["b1", "b2", "s1", "s2", "s10"]


def test_create_cabinet_auto_order_index(conn):
    with transaction(conn):
        cid = ledger.create_cluster(conn, "c")
        for name in ("CAB1", "CAB2", "CAB3"):
            ledger.create_cabinet(conn, cid, name, "0", "0")
    orders = [c["order_index"] for c in ledger.list_cabinets(conn, cid)]
    assert orders == [0, 1, 2]


# ----------------------------- P2：device_type 校验 -----------------------------

@pytest.mark.parametrize("bad", ["nonsense", "", "xyz"])
def test_firmware_package_rejects_bad_device_type(conn, bad):
    with pytest.raises(ValueError):
        with transaction(conn):
            upgrade.create_firmware_package(conn, "a.bin", "bios", bad, "1.0", "p")


@pytest.mark.parametrize("good", ["cpu", "npu", "sfu", "RoCE", "all", "ALL"])
def test_firmware_package_accepts_valid_device_type(conn, good):
    with transaction(conn):
        pid = upgrade.create_firmware_package(conn, f"{good}.bin", "bios", good, "1.0", "p")
    assert pid > 0


# ----------------------------- P2：路径解析 -----------------------------

def test_resolve_db_path_priority(tmp_path, monkeypatch):
    from sprinkler.db import database
    monkeypatch.delenv(database.ENV_DB_PATH, raising=False)
    assert database.resolve_db_path(None) == database.DEFAULT_DB_PATH

    monkeypatch.setenv(database.ENV_DB_PATH, str(tmp_path / "env.db"))
    assert database.resolve_db_path(None) == tmp_path / "env.db"

    explicit = tmp_path / "explicit.db"
    assert database.resolve_db_path(str(explicit)) == explicit


def test_get_connection_does_not_create_tables(tmp_path):
    """只读连接不应触发建表（职责分离）。"""
    db = tmp_path / "only_conn.db"
    conn = get_connection(str(db))
    try:
        tables = [r[0] for r in conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table'")]
        assert tables == []
    finally:
        conn.close()


def test_busy_timeout_set(conn):
    assert conn.execute("PRAGMA busy_timeout").fetchone()[0] == 5000
