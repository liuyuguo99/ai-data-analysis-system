"""B0 冒烟测试：应用可起、演示库可打开、契约数据文件自洽、统一错误格式生效。"""
from __future__ import annotations

import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app import config, storage
from app.main import create_app

PROJECT_ROOT = Path(__file__).resolve().parents[2]
DATA_DIR = PROJECT_ROOT / "data"


@pytest.fixture()
def isolated_meta_db(tmp_path, monkeypatch):
    """测试使用临时 SQLite 元数据库，避免污染 data/app.db。"""
    monkeypatch.setattr(config, "META_DB_PATH", tmp_path / "app.db")
    storage.init_meta_db()
    return tmp_path / "app.db"


@pytest.fixture()
def client(isolated_meta_db):
    app = create_app()
    with TestClient(app) as c:
        yield c


def test_healthz_ok(client):
    resp = client.get("/api/healthz")
    assert resp.status_code == 200
    body = resp.json()
    assert body["status"] == "ok"
    assert body["app"] == "AI 数据分析系统"
    assert body["checks"]["demo_db"]["ok"] is True
    assert body["checks"]["meta_db"]["ok"] is True
    assert set(config.DEMO_TABLES).issubset(set(body["checks"]["demo_db"]["tables"]))


def test_demo_duckdb_open_and_counts():
    con = storage.get_demo_conn(read_only=True)
    try:
        counts = {
            t: con.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0]
            for t in config.DEMO_TABLES
        }
        meta = dict(con.execute("SELECT key, value FROM demo_meta").fetchall())
    finally:
        con.close()
    assert counts["dim_region"] == 8
    assert counts["dim_department"] == 10
    assert 60 <= counts["dim_item"] <= 80
    assert 70_000 <= counts["cases"] <= 90_000
    assert 140_000 <= counts["case_steps"] <= 180_000
    assert 25_000 <= counts["case_evals"] <= 35_000
    for key in ("as_of_date", "seed", "generated_at"):
        assert key in meta and meta[key]
    assert meta["seed"] == "42"
    assert "合成数据" in meta["disclaimer"]


def test_tables_endpoint(client):
    resp = client.get("/api/tables")
    assert resp.status_code == 200
    body = resp.json()
    tables = {item["table"]: item for item in body["items"]}
    assert set(config.DEMO_TABLES) == set(tables.keys())
    assert tables["cases"]["row_count"] == 80002
    assert tables["cases"]["source"] == "demo"
    assert tables["dim_region"]["row_count"] == 8


def test_datasources_endpoint(client):
    resp = client.get("/api/datasources")
    assert resp.status_code == 200
    items = resp.json()["items"]
    assert len(items) == 1
    assert items[0]["type"] == "duckdb_demo"
    assert items[0]["path"] == "data/demo.duckdb"


def test_error_response_format(client):
    # 业务错误：不存在口径 → 404 + 统一 {code, message}
    resp = client.get("/api/metrics/__not_exists__")
    assert resp.status_code == 404
    body = resp.json()
    assert set(body.keys()) == {"code", "message"}
    assert body["code"] == "METRIC_NOT_FOUND"
    # 未知路由：404 + 统一格式
    resp2 = client.get("/api/does-not-exist")
    assert resp2.status_code == 404
    body2 = resp2.json()
    assert set(body2.keys()) == {"code", "message"}
    assert body2["code"] == "NOT_FOUND"
    # 校验错误：422 + 统一格式
    resp3 = client.put("/api/settings", json={"guardrails": {"max_rows": -1}})
    assert resp3.status_code == 422
    assert resp3.json()["code"] == "VALIDATION_ERROR"


def test_settings_get_and_put(client):
    resp = client.get("/api/settings")
    assert resp.status_code == 200
    body = resp.json()
    assert body["llm"]["provider"] == "none"
    assert body["llm"]["api_key_set"] is False
    assert "api_key" not in body["llm"]
    assert body["guardrails"] == {"query_timeout_s": 15, "max_rows": 1000}

    resp2 = client.put(
        "/api/settings",
        json={
            "llm": {
                "provider": "openai_compatible",
                "base_url": "https://api.example.com/v1",
                "api_key": "sk-test-123456",
                "model": "demo-model",
                "timeout_s": 20,
            },
            "guardrails": {"max_rows": 500},
        },
    )
    assert resp2.status_code == 200
    updated = resp2.json()
    assert updated["llm"]["provider"] == "openai_compatible"
    assert updated["llm"]["api_key_set"] is True
    assert updated["llm"]["api_key_masked"] == "sk" + "*" * (len("sk-test-123456") - 4) + "56"
    assert updated["guardrails"]["max_rows"] == 500

    # 不传 api_key 时保持原值
    resp3 = client.put("/api/settings", json={"llm": {"model": "demo-model-2"}})
    assert resp3.status_code == 200
    assert resp3.json()["llm"]["api_key_set"] is True
    assert resp3.json()["llm"]["model"] == "demo-model-2"

    # openai_compatible 缺少 base_url/model 校验失败
    resp4 = client.put("/api/settings", json={"llm": {"provider": "openai_compatible", "base_url": ""}})
    assert resp4.status_code == 422
    assert resp4.json()["code"] == "INVALID_SETTINGS"


def test_seed_data_files_self_consistent():
    metrics_doc = json.loads((DATA_DIR / "seed_metrics.json").read_text(encoding="utf-8"))
    metrics = metrics_doc["metrics"]
    glossary = metrics_doc["glossary"]
    assert 10 <= len(metrics) <= 14
    assert len(glossary) >= 10
    metric_ids = {m["id"] for m in metrics}
    assert len(metric_ids) == len(metrics)
    for m in metrics:
        assert m["status"] == "active"
        assert m["source_sql"] and m["time_field"] and m["formula"]
        assert m["source_tables"]
    for g in glossary:
        for mid in g.get("related_metric_ids", []):
            assert mid in metric_ids, f"术语 {g['term']} 引用了不存在的口径 {mid}"

    eval_doc = json.loads((DATA_DIR / "eval_set.json").read_text(encoding="utf-8"))
    cases = eval_doc["cases"]
    assert 30 <= len(cases) <= 50
    behaviors = {}
    for c in cases:
        behaviors[c["expected_behavior"]] = behaviors.get(c["expected_behavior"], 0) + 1
        if c["expected_behavior"] == "ask":
            assert c["expected_metric_id"] in metric_ids
    assert behaviors.get("ask", 0) >= 25
    assert 3 <= behaviors.get("clarify", 0) <= 5
    assert behaviors.get("explain", 0) == 10

    faults_doc = json.loads((DATA_DIR / "demo_faults.json").read_text(encoding="utf-8"))
    assert 15 <= len(faults_doc["faults"]) <= 20
    assert faults_doc["summary"]["false_positive_rule_ids"] == []

    rules_doc = json.loads((DATA_DIR / "seed_health_rules.json").read_text(encoding="utf-8"))
    assert len(rules_doc["rules"]) == faults_doc["summary"]["default_rules_total"]

    dictionary = (DATA_DIR / "demo_dictionary.md").read_text(encoding="utf-8")
    assert "合成数据" in dictionary
    for t in config.DEMO_TABLES:
        assert t in dictionary
