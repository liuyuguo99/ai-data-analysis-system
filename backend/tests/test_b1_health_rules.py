"""B1 体检规则 CRUD 与种子化测试。"""
from __future__ import annotations

import json
import re
import shutil
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app import config, storage
from app.health import service as health_service
from app.main import create_app

PROJECT_ROOT = Path(__file__).resolve().parents[2]
DATA_DIR = PROJECT_ROOT / "data"
SEED_RULES_DOC = json.loads((DATA_DIR / "seed_health_rules.json").read_text(encoding="utf-8"))
SEED_RULES = SEED_RULES_DOC["rules"]

ISO_RE = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}$")
AUTO_ID_RE = re.compile(r"^hr_[0-9a-f]{8}$")


@pytest.fixture()
def demo_copy(tmp_path, monkeypatch):
    dst = tmp_path / "demo.duckdb"
    shutil.copy(DATA_DIR / "demo.duckdb", dst)
    monkeypatch.setattr(config, "DEMO_DB_PATH", dst)
    monkeypatch.setattr(config, "META_DB_PATH", tmp_path / "app.db")
    monkeypatch.setattr(config, "UPLOAD_DIR", tmp_path / "uploads")
    monkeypatch.setattr(config, "REPORT_DIR", tmp_path / "reports")
    storage.init_meta_db()
    return dst


@pytest.fixture()
def client(demo_copy):
    with TestClient(create_app()) as c:
        yield c


def _create(client, **payload):
    return client.post("/api/health/rules", json=payload)


def test_seed_rules_import_and_idempotent(demo_copy):
    inserted = health_service.ensure_seed_rules()
    assert inserted == 25
    # 幂等：第二次返回 0
    assert health_service.ensure_seed_rules() == 0
    con = storage.get_meta_conn()
    try:
        rows = con.execute("SELECT * FROM health_rules ORDER BY id").fetchall()
        assert len(rows) == 25
        by_id = {r["id"]: r for r in rows}
        for seed in SEED_RULES:
            row = by_id[seed["id"]]
            assert row["name"] == seed["name"]
            assert row["table_name"] == seed["table"]
            assert row["column_name"] == seed["column"]
            assert row["rule_type"] == seed["rule_type"]
            assert float(row["threshold"]) == float(seed["threshold"])
            assert json.loads(row["params_json"]) == seed["params"]
            assert row["severity"] == seed["severity"]
            assert row["enabled"] == 1
            assert row["is_default"] == 1
            assert row["description"] == seed["description"]
            assert ISO_RE.match(row["created_at"])
            assert ISO_RE.match(row["updated_at"])
    finally:
        con.close()


def test_list_rules_lazy_seed_and_filters(client):
    # 首次访问懒加载种子化
    resp = client.get("/api/health/rules")
    assert resp.status_code == 200
    body = resp.json()
    assert body["total"] == 25
    assert len(body["items"]) == 25
    ids = [it["id"] for it in body["items"]]
    assert ids == sorted(ids)
    expected = {r["id"]: r for r in SEED_RULES}
    for item in body["items"]:
        seed = expected[item["id"]]
        assert item["name"] == seed["name"]
        assert item["table"] == seed["table"]
        assert item["column"] == seed["column"]
        assert item["rule_type"] == seed["rule_type"]
        assert item["threshold"] == seed["threshold"]
        assert item["params"] == seed["params"]
        assert item["severity"] == seed["severity"]
        assert item["enabled"] is True
        assert item["is_default"] is True
        assert item["description"] == seed["description"]
        assert ISO_RE.match(item["created_at"])
        assert ISO_RE.match(item["updated_at"])
        assert set(item.keys()) == {
            "id",
            "name",
            "table",
            "column",
            "rule_type",
            "threshold",
            "params",
            "severity",
            "enabled",
            "is_default",
            "description",
            "created_at",
            "updated_at",
        }

    # 按表筛选
    r_table = client.get("/api/health/rules", params={"table": "case_evals"})
    assert r_table.status_code == 200
    assert all(it["table"] == "case_evals" for it in r_table.json()["items"])
    assert r_table.json()["total"] == sum(1 for r in SEED_RULES if r["table"] == "case_evals")
    # 按类型筛选
    r_type = client.get("/api/health/rules", params={"rule_type": "null_rate"})
    assert r_type.json()["total"] == 4
    assert all(it["rule_type"] == "null_rate" for it in r_type.json()["items"])
    # 组合筛选
    r_combo = client.get(
        "/api/health/rules", params={"table": "cases", "rule_type": "null_rate", "enabled": "true"}
    )
    assert {it["id"] for it in r_combo.json()["items"]} == {
        "hr_null_cases_region_code",
        "hr_null_cases_dept_code",
    }
    # 停用一条后可被 enabled=false 筛选
    client.put("/api/health/rules/hr_null_cases_dept_code", json={"enabled": False})
    r_disabled = client.get("/api/health/rules", params={"enabled": "false"})
    assert [it["id"] for it in r_disabled.json()["items"]] == ["hr_null_cases_dept_code"]
    r_enabled = client.get("/api/health/rules", params={"enabled": "true"})
    assert r_enabled.json()["total"] == 24
    # 非法 rule_type 查询
    r_bad = client.get("/api/health/rules", params={"rule_type": "bogus"})
    assert r_bad.status_code == 422
    assert r_bad.json()["code"] == "VALIDATION_ERROR"


def test_create_valid_rules_for_all_types(client):
    payloads = [
        {
            "id": "hr_custom_null",
            "name": "自定义空值率",
            "table": "cases",
            "column": "region_code",
            "rule_type": "null_rate",
            "threshold": 0.5,
            "severity": "low",
            "description": "自定义阈值",
        },
        {
            "name": "自定义组合唯一",
            "table": "case_steps",
            "column": None,
            "rule_type": "uniqueness",
            "params": {"key_columns": ["case_id", "step_no"]},
            "severity": "high",
        },
        {
            "name": "自定义枚举",
            "table": "cases",
            "column": "apply_channel",
            "rule_type": "enum_domain",
            "params": {"allowed_values": ["窗口", "APP"]},
        },
        {
            "name": "自定义范围",
            "table": "cases",
            "column": "actual_days",
            "rule_type": "value_range",
            "params": {"min": 0, "max_ratio_column": "promise_days", "max_ratio": 3},
        },
        {
            "name": "自定义新鲜度",
            "table": "cases",
            "column": "accept_time",
            "rule_type": "freshness",
            "params": {},
        },
        {
            "name": "自定义行数波动",
            "table": "cases",
            "column": "accept_time",
            "rule_type": "row_volume",
            "params": {"baseline_months": 3},
        },
        {
            "name": "自定义孤儿",
            "table": "case_steps",
            "column": "case_id",
            "rule_type": "cross_table_consistency",
            "params": {"mode": "orphan", "parent_table": "cases", "parent_column": "case_id"},
        },
        {
            "name": "自定义汇总",
            "table": "cases",
            "column": "case_status",
            "rule_type": "cross_table_consistency",
            "params": {
                "mode": "summary",
                "child_table": "case_steps",
                "parent_filter": "case_status = '已办结'",
                "child_filter": "step_name = '办结'",
                "join_key": "case_id",
                "time_column": "accept_time",
                "granularity": "month",
            },
        },
        {
            "id": "hr_custom_diff",
            "name": "自定义对拍",
            "table": "cases",
            "column": None,
            "rule_type": "diff_consistency",
            "params": {
                "side_a": {"type": "inline", "columns": ["k", "v"], "rows": [["a", 1]]},
                "side_b": {"type": "inline", "columns": ["k", "v"], "rows": [["a", 1]]},
                "keys": ["k"],
                "compare_columns": ["v"],
                "tolerance": {"abs": 0, "rel": 0},
                "sample_limit": 50,
            },
        },
    ]
    created = []
    for p in payloads:
        r = _create(client, **p)
        assert r.status_code == 201, (p["name"], r.json())
        body = r.json()
        assert body["is_default"] is False
        assert body["enabled"] is True
        assert body["created_at"] == body["updated_at"]
        if "id" in p:
            assert body["id"] == p["id"]
        else:
            assert AUTO_ID_RE.match(body["id"])
        created.append(body["id"])

    # 默认阈值
    by_id = {it["id"]: it for it in client.get("/api/health/rules").json()["items"]}
    assert by_id["hr_custom_null"]["threshold"] == 0.5
    assert by_id["hr_custom_diff"]["threshold"] == 0
    freshness_id = [i for i in created if by_id[i]["rule_type"] == "freshness"][0]
    assert by_id[freshness_id]["threshold"] == 7
    row_volume_id = [i for i in created if by_id[i]["rule_type"] == "row_volume"][0]
    assert by_id[row_volume_id]["threshold"] == 0.4
    # 自定义规则保留在列表中（默认 25 条 + 9 条）
    assert client.get("/api/health/rules").json()["total"] == 34


def test_create_rule_errors(client):
    # 显式 ID 冲突
    r = _create(
        client,
        id="hr_uniq_cases_case_id",
        name="冲突",
        table="cases",
        column="case_id",
        rule_type="uniqueness",
        params={"key_columns": ["case_id"]},
    )
    assert r.status_code == 409
    assert r.json()["code"] == "RULE_ID_EXISTS"
    assert set(r.json().keys()) == {"code", "message"}

    base = {"name": "测试规则", "table": "cases", "column": "region_code", "rule_type": "null_rate"}
    bad_cases = [
        {"name": "", "table": "cases", "column": "region_code", "rule_type": "null_rate"},
        {"name": "x", "table": "no_such_table", "column": "region_code", "rule_type": "null_rate"},
        {"name": "x", "table": "cases", "column": "no_such_col", "rule_type": "null_rate"},
        {"name": "x", "table": "cases", "column": None, "rule_type": "null_rate"},
        {"name": "x", "table": "cases", "column": "region_code", "rule_type": "bogus_type"},
        {**base, "severity": "urgent"},
        {**base, "threshold": -0.1},
        {**base, "threshold": 1.5},
        {**base, "threshold": "abc"},
        {**base, "threshold": True},
        {**base, "params": []},
        {**base, "id": "Bad-ID"},
        {**base, "id": "x"},
        {"name": "x", "table": "cases", "column": None, "rule_type": "uniqueness", "params": {}},
        {
            "name": "x",
            "table": "cases",
            "column": "case_id",
            "rule_type": "uniqueness",
            "params": {"key_columns": ["no_such_col"]},
        },
        {
            "name": "x",
            "table": "cases",
            "column": "case_id",
            "rule_type": "uniqueness",
            "params": {"key_columns": []},
        },
        {
            "name": "x",
            "table": "cases",
            "column": "apply_channel",
            "rule_type": "enum_domain",
            "params": {},
        },
        {
            "name": "x",
            "table": "cases",
            "column": "apply_channel",
            "rule_type": "enum_domain",
            "params": {"allowed_values": []},
        },
        {
            "name": "x",
            "table": "cases",
            "column": "fee_amount",
            "rule_type": "value_range",
            "params": {},
        },
        {
            "name": "x",
            "table": "cases",
            "column": "fee_amount",
            "rule_type": "value_range",
            "params": {"min": 10, "max": 5},
        },
        {
            "name": "x",
            "table": "cases",
            "column": "finish_time",
            "rule_type": "value_range",
            "params": {"gte_column": "no_such_col"},
        },
        {
            "name": "x",
            "table": "cases",
            "column": "actual_days",
            "rule_type": "value_range",
            "params": {"max_ratio_column": "promise_days", "max_ratio": 0},
        },
        {
            "name": "x",
            "table": "cases",
            "column": "accept_time",
            "rule_type": "freshness",
            "params": {"reference_date": "2026/12/30"},
        },
        {
            "name": "x",
            "table": "cases",
            "column": "accept_time",
            "rule_type": "row_volume",
            "params": {"baseline_months": 0},
        },
        {
            "name": "x",
            "table": "cases",
            "column": "accept_time",
            "rule_type": "row_volume",
            "threshold": 1.5,
        },
        {
            "name": "x",
            "table": "case_steps",
            "column": "case_id",
            "rule_type": "cross_table_consistency",
            "params": {},
        },
        {
            "name": "x",
            "table": "case_steps",
            "column": "case_id",
            "rule_type": "cross_table_consistency",
            "params": {"mode": "orphan", "parent_table": "no_such", "parent_column": "case_id"},
        },
        {
            "name": "x",
            "table": "case_steps",
            "column": "case_id",
            "rule_type": "cross_table_consistency",
            "params": {"mode": "orphan", "parent_table": "cases", "parent_column": "no_such"},
        },
        {
            "name": "x",
            "table": "cases",
            "column": "case_status",
            "rule_type": "cross_table_consistency",
            "params": {
                "mode": "summary",
                "child_table": "case_steps",
                "join_key": "no_such",
                "time_column": "accept_time",
            },
        },
        {
            "name": "x",
            "table": "cases",
            "column": "case_status",
            "rule_type": "cross_table_consistency",
            "params": {
                "mode": "summary",
                "child_table": "case_steps",
                "join_key": "case_id",
                "time_column": "accept_time",
                "granularity": "day",
            },
        },
        {
            "name": "x",
            "table": "cases",
            "column": "case_status",
            "rule_type": "cross_table_consistency",
            "params": {
                "mode": "summary",
                "child_table": "case_steps",
                "parent_filter": "case_status = '已办结'; DROP TABLE cases",
                "join_key": "case_id",
                "time_column": "accept_time",
            },
        },
        {
            "name": "x",
            "table": "cases",
            "column": None,
            "rule_type": "diff_consistency",
            "params": {
                "side_a": {"type": "inline", "columns": ["k"], "rows": [["a"]]},
                "keys": ["k"],
            },
        },
        {
            "name": "x",
            "table": "cases",
            "column": None,
            "rule_type": "diff_consistency",
            "params": {
                "side_a": {"type": "inline", "columns": ["k"], "rows": [["a"]]},
                "side_b": {"type": "inline", "columns": ["k"], "rows": [["a"]]},
                "keys": [],
            },
        },
        {
            "name": "x",
            "table": "cases",
            "column": None,
            "rule_type": "diff_consistency",
            "params": {
                "side_a": {"type": "inline", "columns": ["k", "v"], "rows": [["a"]]},
                "side_b": {"type": "inline", "columns": ["k", "v"], "rows": [["a", 1]]},
                "keys": ["k"],
            },
        },
        {
            "name": "x",
            "table": "cases",
            "column": None,
            "rule_type": "diff_consistency",
            "params": {
                "side_a": {"type": "inline", "columns": ["k"], "rows": [["a"]]},
                "side_b": {"type": "inline", "columns": ["k"], "rows": [["a"]]},
                "keys": ["k"],
                "aggregations": [{"name": "总计", "dimensions": [], "measure": "k", "agg": "median"}],
            },
        },
        {
            "name": "x",
            "table": "cases",
            "column": None,
            "rule_type": "diff_consistency",
            "params": {
                "side_a": {"type": "table", "table": "no_such_table"},
                "side_b": {"type": "inline", "columns": ["k"], "rows": [["a"]]},
                "keys": ["k"],
            },
        },
        {
            "name": "x",
            "table": "cases",
            "column": None,
            "rule_type": "diff_consistency",
            "params": {
                "side_a": {"type": "inline", "columns": ["k"], "rows": [["a"]]},
                "side_b": {"type": "inline", "columns": ["k"], "rows": [["a"]]},
                "keys": ["k"],
                "sample_limit": 0,
            },
        },
    ]
    for payload in bad_cases:
        r = _create(client, **payload)
        assert r.status_code == 400, (payload, r.status_code, r.text)
        body = r.json()
        assert body["code"] == "INVALID_RULE_CONFIG", (payload, body)
        assert set(body.keys()) == {"code", "message"}
        assert body["message"]

    # 缺少必填字段 -> 422 VALIDATION_ERROR
    r_missing = _create(client, name="缺少表")
    assert r_missing.status_code == 422
    assert r_missing.json()["code"] == "VALIDATION_ERROR"


def test_update_rule_partial_and_validation(client):
    r = _create(
        client,
        id="hr_custom_update",
        name="待更新规则",
        table="cases",
        column="region_code",
        rule_type="null_rate",
        threshold=0.5,
        severity="low",
        description="初始说明",
    )
    assert r.status_code == 201
    created = r.json()

    # 部分更新：table/rule_type 不可改（忽略）
    r2 = client.put(
        "/api/health/rules/hr_custom_update",
        json={
            "name": "更新后的规则",
            "threshold": 0.2,
            "severity": "high",
            "enabled": False,
            "description": "更新说明",
            "table": "case_evals",
            "rule_type": "freshness",
        },
    )
    assert r2.status_code == 200
    updated = r2.json()
    assert updated["id"] == "hr_custom_update"
    assert updated["name"] == "更新后的规则"
    assert updated["table"] == "cases"
    assert updated["column"] == "region_code"
    assert updated["rule_type"] == "null_rate"
    assert updated["threshold"] == 0.2
    assert updated["severity"] == "high"
    assert updated["enabled"] is False
    assert updated["description"] == "更新说明"
    assert updated["is_default"] is False
    assert updated["created_at"] == created["created_at"]
    assert updated["updated_at"] >= created["updated_at"]

    # 只改描述，其余不变
    r3 = client.put("/api/health/rules/hr_custom_update", json={"description": "仅改描述"})
    assert r3.status_code == 200
    assert r3.json()["description"] == "仅改描述"
    assert r3.json()["threshold"] == 0.2
    assert r3.json()["enabled"] is False

    # 显式 threshold=null 恢复默认值 0.05
    r4 = client.put("/api/health/rules/hr_custom_update", json={"threshold": None})
    assert r4.status_code == 200
    assert r4.json()["threshold"] == 0.05

    # 停用规则仍在列表中；enabled=false 可筛出
    r5 = client.get("/api/health/rules", params={"enabled": "false"})
    assert [it["id"] for it in r5.json()["items"]] == ["hr_custom_update"]

    # 非法更新
    r_bad = client.put("/api/health/rules/hr_custom_update", json={"threshold": 2.0})
    assert r_bad.status_code == 400 and r_bad.json()["code"] == "INVALID_RULE_CONFIG"
    r_bad2 = client.put("/api/health/rules/hr_custom_update", json={"column": None})
    assert r_bad2.status_code == 400 and r_bad2.json()["code"] == "INVALID_RULE_CONFIG"
    r_bad3 = client.put("/api/health/rules/hr_custom_update", json={"severity": "critical"})
    assert r_bad3.status_code == 400 and r_bad3.json()["code"] == "INVALID_RULE_CONFIG"
    r_bad4 = client.put("/api/health/rules/hr_custom_update", json={"name": "  "})
    assert r_bad4.status_code == 400 and r_bad4.json()["code"] == "INVALID_RULE_CONFIG"
    # 失败更新不改变原值
    cur = client.get("/api/health/rules", params={"table": "cases"}).json()["items"]
    me = [it for it in cur if it["id"] == "hr_custom_update"][0]
    assert me["threshold"] == 0.05
    assert me["severity"] == "high"
    assert me["column"] == "region_code"

    # params 更新（enum 规则）
    r_enum = _create(
        client,
        id="hr_custom_enum_update",
        name="枚举更新",
        table="cases",
        column="apply_channel",
        rule_type="enum_domain",
        params={"allowed_values": ["窗口"]},
    )
    assert r_enum.status_code == 201
    r6 = client.put(
        "/api/health/rules/hr_custom_enum_update",
        json={"params": {"allowed_values": ["窗口", "网上大厅"]}},
    )
    assert r6.status_code == 200
    assert r6.json()["params"] == {"allowed_values": ["窗口", "网上大厅"]}
    # 非法 params 拒绝且不生效
    r7 = client.put(
        "/api/health/rules/hr_custom_enum_update",
        json={"params": {"allowed_values": []}},
    )
    assert r7.status_code == 400 and r7.json()["code"] == "INVALID_RULE_CONFIG"
    still = [it for it in client.get("/api/health/rules").json()["items"] if it["id"] == "hr_custom_enum_update"][0]
    assert still["params"] == {"allowed_values": ["窗口", "网上大厅"]}

    # 不存在
    r_missing = client.put("/api/health/rules/hr_not_exist", json={"name": "x"})
    assert r_missing.status_code == 404
    assert r_missing.json()["code"] == "RULE_NOT_FOUND"
    assert set(r_missing.json().keys()) == {"code", "message"}


def test_delete_rule(client):
    r = _create(
        client,
        id="hr_custom_delete",
        name="待删除",
        table="cases",
        column="region_code",
        rule_type="null_rate",
        threshold=0.06,
    )
    assert r.status_code == 201
    before_total = client.get("/api/health/rules").json()["total"]
    r_del = client.delete("/api/health/rules/hr_custom_delete")
    assert r_del.status_code == 200
    assert r_del.json() == {"deleted": True, "id": "hr_custom_delete"}
    after_total = client.get("/api/health/rules").json()["total"]
    assert after_total == before_total - 1
    r_del2 = client.delete("/api/health/rules/hr_custom_delete")
    assert r_del2.status_code == 404
    assert r_del2.json()["code"] == "RULE_NOT_FOUND"
