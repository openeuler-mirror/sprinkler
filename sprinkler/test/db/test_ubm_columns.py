"""UBM / BMC 串口字段与 schema 迁移回归测试。

依赖说明：仅使用标准库 + sprinkler 自身模块，不依赖 pandas 以外的第三方库。
运行：python -m pytest sprinkler/test/db/test_ubm_columns.py -v
"""

import sqlite3

import pytest

from sprinkler.db.database import init_db
from sprinkler.db.dao import ledger
from sprinkler.db.importer import normalize_category
from sprinkler.db.migrations import SCHEMA_VERSION, detect_version

UBM_COLUMNS = (
    "ubm_frontend_ip", "ubm_frontend_user", "ubm_frontend_password",
    "ubm_backend_ip", "ubm_backend_user", "ubm_backend_password",
    "ubm_com_ip", "ubm_com_user", "ubm_com_password", "ubm_com_port",
    "ubm_chip_gen",
)
BMC_COM_COLUMNS = ("bmc_com_ip", "bmc_com_user", "bmc_com_password", "bmc_com_port")


def _columns(conn, table="blade"):
    return [row[1] for row in conn.execute(f"PRAGMA table_info({table})")]


def _make_v1_db(path):
    """构造一个 v1 结构的旧库（含 ubm_ip / ubm_port）。"""
    conn = sqlite3.connect(str(path))
    conn.executescript("""
        CREATE TABLE cluster (id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT NOT NULL UNIQUE,
            description TEXT DEFAULT '', created_at TEXT NOT NULL, updated_at TEXT NOT NULL);
        CREATE TABLE cabinet (id INTEGER PRIMARY KEY AUTOINCREMENT,
            cluster_id INTEGER NOT NULL REFERENCES cluster(id) ON DELETE CASCADE,
            name TEXT NOT NULL, superpod_id TEXT NOT NULL, ca TEXT NOT NULL,
            frame_num TEXT DEFAULT '', order_index INTEGER NOT NULL DEFAULT 0,
            created_at TEXT NOT NULL, UNIQUE (cluster_id, name));
        CREATE TABLE blade (id INTEGER PRIMARY KEY AUTOINCREMENT,
            cabinet_id INTEGER NOT NULL REFERENCES cabinet(id) ON DELETE CASCADE,
            slot TEXT NOT NULL, board_type TEXT DEFAULT '', serial TEXT DEFAULT '',
            device_type TEXT NOT NULL, is_server INTEGER NOT NULL DEFAULT 0,
            bmc_ip TEXT DEFAULT '', bmc_user TEXT DEFAULT 'Administrator',
            bmc_password TEXT DEFAULT '', ubm_ip TEXT DEFAULT '', ubm_port INTEGER,
            os_ip TEXT DEFAULT '', os_user TEXT DEFAULT 'root', os_password TEXT DEFAULT '',
            os_port INTEGER DEFAULT 22, os_type TEXT DEFAULT '',
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL,
            UNIQUE (cabinet_id, slot));
        INSERT INTO cluster (name, created_at, updated_at) VALUES ('c1', 'T', 'T');
        INSERT INTO cabinet (cluster_id, name, superpod_id, ca, created_at)
            VALUES (1, 'CAB1', '0', '0', 'T');
        INSERT INTO blade (cabinet_id, slot, device_type, bmc_ip, ubm_ip, ubm_port,
                           os_ip, created_at, updated_at)
            VALUES (1, 's1', 'cpu', '10.0.0.1', '100.0.0.1', 10011, '192.168.1.1', 'T', 'T'),
                   (1, 's2', 'npu', '10.0.0.2', '100.0.0.2', 22, '', 'T', 'T');
    """)
    conn.commit()
    conn.close()


# ----------------------------- schema / 迁移 -----------------------------

def test_fresh_db_has_target_schema(tmp_path):
    db = tmp_path / "fresh.db"
    conn = init_db(str(db))
    try:
        cols = _columns(conn)
        for col in UBM_COLUMNS + BMC_COM_COLUMNS:
            assert col in cols, f"缺少列 {col}"
        assert "ubm_ip" not in cols
        assert "ubm_port" not in cols
        assert len(cols) == 32
        assert conn.execute("PRAGMA user_version").fetchone()[0] == SCHEMA_VERSION
    finally:
        conn.close()


def test_detect_version_for_legacy_db(tmp_path):
    db = tmp_path / "legacy.db"
    _make_v1_db(db)
    conn = sqlite3.connect(str(db))
    try:
        assert detect_version(conn) == 1
    finally:
        conn.close()


def test_migrate_v1_moves_ubm_ip_to_backend(tmp_path):
    db = tmp_path / "legacy.db"
    _make_v1_db(db)
    conn = init_db(str(db))
    try:
        rows = {r["slot"]: r for r in conn.execute("SELECT * FROM blade")}
        assert rows["s1"]["ubm_backend_ip"] == "100.0.0.1"
        assert rows["s2"]["ubm_backend_ip"] == "100.0.0.2"
        assert "ubm_ip" not in _columns(conn)
    finally:
        conn.close()


def test_migrate_renames_port_and_cleans_fake_22(tmp_path):
    db = tmp_path / "legacy.db"
    _make_v1_db(db)
    conn = init_db(str(db))
    try:
        rows = {r["slot"]: r for r in conn.execute("SELECT * FROM blade")}
        assert rows["s1"]["ubm_com_port"] == 10011
        assert rows["s2"]["ubm_com_port"] is None, "历史的假 22 应被清洗为 NULL"
        assert "ubm_port" not in _columns(conn)
    finally:
        conn.close()


def test_migrate_preserves_other_fields(tmp_path):
    db = tmp_path / "legacy.db"
    _make_v1_db(db)
    conn = init_db(str(db))
    try:
        row = conn.execute("SELECT * FROM blade WHERE slot='s1'").fetchone()
        assert row["bmc_ip"] == "10.0.0.1"
        assert row["os_ip"] == "192.168.1.1"
        assert row["device_type"] == "cpu"
        assert conn.execute("PRAGMA foreign_key_check").fetchall() == []
    finally:
        conn.close()


def test_migrate_creates_backup_and_keeps_three(tmp_path):
    db = tmp_path / "legacy.db"
    for _ in range(4):
        if db.exists():
            db.unlink()
        _make_v1_db(db)
        conn = init_db(str(db))
        conn.close()
    backups = list((tmp_path / "backup").glob("legacy.bak.v1_*.db"))
    assert len(backups) == 3, f"应保留最近 3 份备份，实际 {len(backups)}"


def test_migration_is_idempotent(tmp_path):
    db = tmp_path / "legacy.db"
    _make_v1_db(db)
    init_db(str(db)).close()
    conn = init_db(str(db))
    try:
        assert conn.execute("PRAGMA user_version").fetchone()[0] == SCHEMA_VERSION
        assert len(_columns(conn)) == 32
    finally:
        conn.close()


# ----------------------------- 类别归一化 -----------------------------

@pytest.mark.parametrize("label,face,gen", [
    ("BMC IP", "bmc", ""),
    ("BMC COM", "bmc_com", ""),
    ("BMCCOM", "bmc_com", ""),
    ("BMC BIOS", None, ""),
    ("1213后台IP", "ubm_backend", "1213"),
    ("1213前台IP", "ubm_frontend", "1213"),
    ("1213COM", "ubm_com", "1213"),
    ("1231后台IP", "ubm_backend", "1231"),
    ("1231前台IP", "ubm_frontend", "1231"),
    ("1231COM", "ubm_com", "1231"),
    ("1260 COM", "ubm_com", "1260"),
    ("1260前台IP", "ubm_frontend", "1260"),
    ("5981后台IP", "ubm_backend", "5981"),
    ("CPU OS IP", "os", ""),
])
def test_normalize_category(label, face, gen):
    assert normalize_category(label) == (face, gen)


def test_bmc_com_never_maps_to_ubm():
    """BMC 串口绝不能落入任何 ubm_* 归一化 key。"""
    for label in ("BMC COM", "BMCCOM", "bmc com", "BMC  COM "):
        face, _ = normalize_category(label)
        assert face == "bmc_com"
        assert not str(face).startswith("ubm")


# ----------------------------- DAO 兼容 -----------------------------

def test_create_blade_accepts_deprecated_aliases(tmp_path):
    conn = init_db(str(tmp_path / "x.db"))
    try:
        cid = ledger.create_cluster(conn, "c")
        kid = ledger.create_cabinet(conn, cid, "CAB", "0", "0")
        bid = ledger.create_blade(conn, kid, "s1", "cpu", ubm_ip="1.1.1.1", ubm_port=10011)
        row = ledger.get_blade(conn, bid)
        assert row["ubm_backend_ip"] == "1.1.1.1"
        assert row["ubm_com_port"] == 10011
    finally:
        conn.close()


def test_create_blade_new_fields(tmp_path):
    conn = init_db(str(tmp_path / "y.db"))
    try:
        cid = ledger.create_cluster(conn, "c")
        kid = ledger.create_cabinet(conn, cid, "CAB", "0", "0")
        bid = ledger.create_blade(
            conn, kid, "s1", "cpu",
            bmc_com_ip="10.1.1.1", bmc_com_port=10021,
            ubm_frontend_ip="1.2.3.4", ubm_frontend_user="huawei",
            ubm_backend_ip="1.2.3.5", ubm_backend_user="root",
            ubm_com_ip="1.2.3.6", ubm_com_port=10023, ubm_chip_gen="1213",
        )
        row = ledger.get_blade(conn, bid)
        assert row["bmc_com_ip"] == "10.1.1.1"
        assert row["bmc_com_port"] == 10021
        assert row["ubm_frontend_ip"] == "1.2.3.4"
        assert row["ubm_frontend_user"] == "huawei"
        assert row["ubm_backend_user"] == "root"
        assert row["ubm_com_port"] == 10023
        assert row["ubm_chip_gen"] == "1213"
    finally:
        conn.close()


def test_update_blade_supports_new_fields(tmp_path):
    conn = init_db(str(tmp_path / "z.db"))
    try:
        cid = ledger.create_cluster(conn, "c")
        kid = ledger.create_cabinet(conn, cid, "CAB", "0", "0")
        bid = ledger.create_blade(conn, kid, "s1", "cpu")
        ledger.update_blade(conn, bid, ubm_frontend_ip="9.9.9.9")
        assert ledger.get_blade(conn, bid)["ubm_frontend_ip"] == "9.9.9.9"
    finally:
        conn.close()
