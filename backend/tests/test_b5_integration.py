"""B5 集成收尾测试：契约 v1.1 DDL 补齐、对拍数据集显示名、反馈回归闭环（同义词修复）。"""
from __future__ import annotations

import json

import pytest
from fastapi.testclient import TestClient

from app import config, storage
from app.main import create_app


@pytest.fixture()
def isolated_env(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "META_DB_PATH", tmp_path / "app.db")
    monkeypatch.setattr(config, "UPLOAD_DIR", tmp_path / "uploads")
    storage.init_meta_db()
    return tmp_path


@pytest.fixture()
def client(isolated_env):
    app = create_app()
    with TestClient(app) as c:
        yield c


def _columns(table: str) -> set[str]:
    con = storage.get_meta_conn()
    try:
        return {r[1] for r in con.execute(f"PRAGMA table_info({table})").fetchall()}
    finally:
        con.close()


def test_meta_schema_contains_v11_columns(isolated_env):
    """storage.py:META_SCHEMA_SQL 与 CONTRACT v1.1 §3.1 DDL 同步（新建库即含补齐列）。"""
    assert {"base_table", "base_joins_json"} <= _columns("metrics")
    assert {
        "expected_candidates_json",
        "expected_terms_json",
        "expected_limit",
        "expected_sort",
    } <= _columns("eval_cases")
    assert {"baseline_note", "baseline_results_json"} <= _columns("eval_runs")
    assert "name" in _columns("diff_datasets")


def test_diff_dataset_upload_stores_display_name(client):
    csv_bytes = "region,cnt\nQC01,10\nQC02,20\n".encode("utf-8")
    r = client.post(
        "/api/diff/datasets",
        files={"file": ("baseline.csv", csv_bytes, "text/csv")},
        data={"name": "  月度基线  "},
    )
    assert r.status_code == 201
    body = r.json()
    assert body["name"] == "月度基线"
    con = storage.get_meta_conn()
    try:
        row = con.execute(
            "SELECT name, filename FROM diff_datasets WHERE id = ?", [body["dataset_id"]]
        ).fetchone()
    finally:
        con.close()
    assert row["name"] == "月度基线" and row["filename"] == "baseline.csv"

    r2 = client.post(
        "/api/diff/datasets",
        files={"file": ("b.csv", csv_bytes, "text/csv")},
    )
    assert r2.status_code == 201 and r2.json()["name"] is None


def test_feedback_regression_closed_loop_by_synonym_fix(client):
    """端到端闭环（API 级）：答不上来 → 点踩 → 沉淀回归（修正期望）→ 失败 → 加同义词 v2 → 通过 → fixed。"""
    q = "上个月各区县的业务办理量是多少？"
    ans = client.post("/api/nlq/ask", json={"question": q, "mode": "rule"}).json()
    assert ans["answer_type"] == "clarification" and ans["intent"] == "other"

    fb = client.post(
        "/api/feedback",
        json={
            "qa_id": ans["id"],
            "rating": "down",
            "error_type": "metric_wrong",
            "note": "「业务办理量」应识别为办件量",
        },
    )
    assert fb.status_code == 201
    feedback_id = fb.json()["id"]

    reg = client.put(
        f"/api/feedback/{feedback_id}",
        json={
            "create_eval_case": True,
            "expected_override": {
                "expected_behavior": "ask",
                "expected_intent": "ask_metric",
                "expected_metric_id": "m_case_volume",
                "expected_dimensions": ["region"],
                "expected_time_range": {"type": "last_month"},
            },
        },
    )
    assert reg.status_code == 200
    case_id = reg.json()["regression_case_id"]
    assert case_id == f"fb_{feedback_id}"

    # 修正前回归：失败
    r1 = client.post("/api/eval/run", json={"mode": "rule", "case_ids": [case_id]})
    assert r1.status_code == 201
    run1 = r1.json()
    assert run1["total_cases"] == 1 and run1["passed_cases"] == 0
    assert run1["case_results"][0]["passed"] is False
    assert run1["case_results"][0]["failure_reason"]

    # 修改口径：加同义词 → v2
    metric = client.get("/api/metrics/m_case_volume").json()
    payload = {
        k: metric[k]
        for k in (
            "name",
            "aliases",
            "definition",
            "base_table",
            "base_joins",
            "dimensions",
            "filters",
            "time_field",
            "formula",
            "source_sql",
            "source_tables",
            "owner",
            "unit",
            "is_additive",
            "precision",
        )
    }
    payload["aliases"] = metric["aliases"] + ["业务办理量"]
    payload["change_note"] = "新增同义词：业务办理量"
    up = client.put("/api/metrics/m_case_volume", json=payload)
    assert up.status_code == 200 and up.json()["version"] == 2

    # 修正后回归：通过
    r2 = client.post("/api/eval/run", json={"mode": "rule", "case_ids": [case_id]})
    assert r2.status_code == 201
    run2 = r2.json()
    assert run2["total_cases"] == 1 and run2["passed_cases"] == 1
    assert run2["accuracy"] == 1
    assert run2["case_results"][0]["passed"] is True
    assert all(c["ok"] for c in run2["case_results"][0]["checks"])

    # 反馈置已修复（需处理说明）
    bad = client.put(f"/api/feedback/{feedback_id}", json={"status": "fixed"})
    assert bad.status_code == 400 and bad.json()["code"] == "RESOLUTION_NOTE_REQUIRED"
    ok = client.put(
        f"/api/feedback/{feedback_id}",
        json={
            "status": "fixed",
            "resolution_note": "已为办件量新增同义词「业务办理量」（v2），回归用例通过",
        },
    )
    assert ok.status_code == 200
    body = ok.json()
    assert body["status"] == "fixed" and body["regression_case_id"] == case_id
    # 问数历史与反馈状态同步
    qa = client.get(f"/api/nlq/{ans['id']}").json()
    assert qa["feedback_status"] == "down"
