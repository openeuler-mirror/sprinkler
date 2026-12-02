"""db 模块 CLI 能力回归测试：机柜全库查找、刀片详细视图、导入警告可见。

覆盖本轮改动：
1. 删除 -db-keyword 与 list_clusters 分页（API 层面收敛）
2. -db-cab 全库搜索机柜，-sp/-db-name 用于消歧
3. 导入警告在完全成功时也要展示
4. -db-blade 单块刀片详细视图
"""

import pytest

from sprinkler.db import dao
from sprinkler.db.database import init_db, transaction
from sprinkler.db.importer import format_import_result


@pytest.fixture()
def conn(tmp_path):
    connection = init_db(str(tmp_path / "t.db"))
    yield connection
    connection.close()


def _seed(conn, cluster_name="superpod_0", cabinets=("C02-A04",), slots=("s1", "s2")):
    with transaction(conn):
        cid = ledger_create_cluster(conn, cluster_name)
        for name in cabinets:
            kid = dao.create_cabinet(conn, cid, name, "0", "0")
            for slot in slots:
                dao.create_blade(conn, kid, slot, "cpu",
                                 bmc_ip=f"10.0.0.{len(slot)}",
                                 ubm_backend_ip="100.0.0.1",
                                 ubm_frontend_ip="100.0.0.2",
                                 ubm_com_ip="100.0.0.3", ubm_com_port=10001,
                                 bmc_com_ip="10.1.1.1", bmc_com_port=10021,
                                 os_ip="192.168.1.1", ubm_chip_gen="1213")
    return cid


def ledger_create_cluster(conn, name):
    return dao.create_cluster(conn, name)


# ----------------------------- list_clusters 收敛 -----------------------------

def test_list_clusters_returns_list(conn):
    """list_clusters 现在直接返回列表（不再有 keyword/page/size）。"""
    _seed(conn)
    clusters = dao.list_clusters(conn)
    assert isinstance(clusters, list)
    assert clusters[0]["name"] == "superpod_0"


def test_list_clusters_has_cabinet_count(conn):
    _seed(conn, cabinets=("A", "B"))
    clusters = dao.list_clusters(conn)
    assert clusters[0]["cabinet_count"] == 2


# ----------------------------- 机柜全库查找 -----------------------------

def test_find_cabinet_across_clusters(conn):
    _seed(conn, cluster_name="superpod_0")
    found = dao.find_cabinets_by_name(conn, "C02-A04")
    assert len(found) == 1
    assert found[0]["cluster_name"] == "superpod_0"


def test_find_cabinet_with_cluster_filter(conn):
    _seed(conn, cluster_name="superpod_0", slots=("s1",))
    _seed(conn, cluster_name="superpod_1", slots=("s1",))
    assert len(dao.find_cabinets_by_name(conn, "C02-A04")) == 2
    only = dao.find_cabinets_by_name(conn, "C02-A04", "superpod_1")
    assert len(only) == 1
    assert only[0]["cluster_name"] == "superpod_1"


def test_find_cabinet_missing(conn):
    _seed(conn)
    assert dao.find_cabinets_by_name(conn, "NOPE") == []


# ----------------------------- 刀片按槽位查找 -----------------------------

def test_get_blade_by_slot(conn):
    _seed(conn, slots=("s31",))
    cab = dao.find_cabinets_by_name(conn, "C02-A04")[0]
    blade = dao.get_blade_by_slot(conn, cab["id"], "s31")
    assert blade is not None
    assert blade["ubm_chip_gen"] == "1213"


def test_get_blade_by_slot_case_insensitive(conn):
    _seed(conn, slots=("s31",))
    cab = dao.find_cabinets_by_name(conn, "C02-A04")[0]
    assert dao.get_blade_by_slot(conn, cab["id"], "S31") is not None


def test_get_blade_by_slot_missing(conn):
    _seed(conn)
    cab = dao.find_cabinets_by_name(conn, "C02-A04")[0]
    assert dao.get_blade_by_slot(conn, cab["id"], "s99") is None


# ----------------------------- 刀片详情展示逻辑 -----------------------------

def test_blade_sections_cover_new_columns():
    """详情视图必须覆盖全部 UBM / BMC 串口字段。"""
    from sprinkler.db.cli import _BLADE_SECTIONS
    covered = {key for _, fields in _BLADE_SECTIONS for key, _ in fields}
    for field in ("bmc_com_ip", "bmc_com_user", "bmc_com_password", "bmc_com_port",
                  "ubm_frontend_ip", "ubm_frontend_user", "ubm_frontend_password",
                  "ubm_backend_ip", "ubm_backend_user", "ubm_backend_password",
                  "ubm_com_ip", "ubm_com_user", "ubm_com_password", "ubm_com_port",
                  "ubm_chip_gen"):
        assert field in covered, f"详情视图缺少 {field}"


def test_password_is_masked():
    from sprinkler.db.cli import _display
    assert _display("bmc_password", "secret") == "******"
    assert _display("ubm_com_password", "") == "-"
    assert _display("bmc_com_password", None) == "-"


def test_empty_values_display_dash():
    from sprinkler.db.cli import _display
    assert _display("ubm_frontend_ip", "") == "-"
    assert _display("ubm_com_port", None) == "-"
    assert _display("ubm_backend_ip", "1.2.3.4") == "1.2.3.4"


# ----------------------------- 导入警告必须可见 -----------------------------

def _ok_result(warnings=None, partial=False):
    return {"success": True, "partial": partial,
            "stats": {"cluster": 1, "cabinets": 2, "blades": 3,
                      "blades_skipped": 0},
            "warnings": warnings or [], "message": "导入成功"}


def test_import_warnings_shown_on_full_success():
    """完全成功但存在警告时，警告不能被吞掉。"""
    warn = {"code": "BMC_IP_MISSING", "severity": "warning", "sheet": "C01-B04",
            "row": 36, "column": "BMC IP", "reason": "CPU5 缺少 BMC IP"}
    text = format_import_result(_ok_result([warn]))
    assert "导入成功" in text
    assert "警告 1 条" in text
    assert "BMC_IP_MISSING" in text
    assert "C01-B04" in text


def test_import_warnings_grouped_by_code():
    warns = [{"code": "BMC_IP_MISSING", "sheet": "s", "row": 1,
              "column": "c", "reason": "r1"},
             {"code": "BMC_IP_MISSING", "sheet": "s", "row": 2,
              "column": "c", "reason": "r2"},
             {"code": "OS_IP_MISSING", "sheet": "s", "row": 3,
              "column": "c", "reason": "r3"}]
    text = format_import_result(_ok_result(warns))
    assert "警告 3 条" in text
    assert "BMC_IP_MISSING×2" in text
    assert "OS_IP_MISSING×1" in text


def test_import_no_warnings_output_clean():
    text = format_import_result(_ok_result())
    assert "警告" not in text


def test_import_warnings_truncated_but_counted():
    from sprinkler.db.importer import MAX_WARNINGS_SHOWN
    warns = [{"code": "BMC_IP_MISSING", "sheet": "s", "row": i,
              "column": "c", "reason": f"r{i}"} for i in range(MAX_WARNINGS_SHOWN + 5)]
    text = format_import_result(_ok_result(warns))
    assert f"警告 {MAX_WARNINGS_SHOWN + 5} 条" in text
    assert "已省略" in text


def test_failed_import_shows_errors_and_warnings():
    result = {"success": False, "partial": False, "message": "校验失败，整单拒绝导入",
              "errors": [{"sheet": "C04-A04", "row": 104, "column": "槽位",
                          "reason": "槽位 B104 已被占用"}],
              "warnings": [{"code": "BMC_IP_MISSING", "sheet": "s",
                            "row": 1, "column": "c", "reason": "r"}]}
    text = format_import_result(result)
    assert "槽位 B104 已被占用" in text
    assert "BMC_IP_MISSING" in text
