"""B1 体检执行与验收测试：演示库 18/7 验收、证据比对、导出、问题状态与 diff_consistency。"""
from __future__ import annotations

import json
import re
import shutil
import sys
import types
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app import config, storage
from app.api.errors import ApiError
from app.main import create_app

PROJECT_ROOT = Path(__file__).resolve().parents[2]
DATA_DIR = PROJECT_ROOT / "data"
SEED_RULES = json.loads((DATA_DIR / "seed_health_rules.json").read_text(encoding="utf-8"))["rules"]
FAULTS_DOC = json.loads((DATA_DIR / "demo_faults.json").read_text(encoding="utf-8"))
TRIGGERED_IDS = set(FAULTS_DOC["summary"]["triggered_rule_ids"])
FAULT_BY_RULE = {f["expected_rule_id"]: f for f in FAULTS_DOC["faults"]}

ISO_RE = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}$")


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


def _strip_samples(ev: dict) -> dict:
    """去掉允许因排序策略不同的样本字段，保留核心计数与结构。"""
    out: dict = {}
    for k, v in ev.items():
        if k in ("sample_rows", "sample_keys", "sample_values"):
            continue
        if k == "mismatched_periods":
            out[k] = [
                {kk: vv for kk, vv in period.items() if kk != "sample_keys"}
                for period in v
            ]
        else:
            out[k] = v
    return out


def test_full_run_matches_demo_faults(client):
    t_start = __import__("time").perf_counter()
    resp = client.post("/api/health/run", json={})
    wall = __import__("time").perf_counter() - t_start
    assert resp.status_code == 200
    body = resp.json()

    # 验收硬标准
    assert body["status"] == "completed"
    assert body["rules_total"] == 25
    assert body["rules_passed"] == 7
    assert body["issues_total"] == 18
    assert len(body["issues"]) == 18
    assert body["duration_ms"] >= 0
    assert body["duration_ms"] < 30000
    assert wall < 30
    assert ISO_RE.match(body["started_at"])
    assert ISO_RE.match(body["finished_at"])
    assert body["id"] == body["run_id"]
    assert "rule_errors" not in body

    triggered = {it["rule_id"] for it in body["issues"]}
    assert triggered == TRIGGERED_IDS
    assert not (triggered - TRIGGERED_IDS)
    assert len(triggered) == body["issues_total"]  # 一条规则最多 1 条 issue
    passed = {r["id"] for r in SEED_RULES if r["id"] not in triggered}
    assert len(passed) == body["rules_passed"]
    assert passed == set(FAULTS_DOC["summary"]["passed_rule_ids"])

    # 严重级别 / 类型分布
    expected_sev: dict[str, int] = {}
    for sev in ("high", "medium", "low"):
        c = sum(1 for r in SEED_RULES if r["id"] in triggered and r["severity"] == sev)
        if c:
            expected_sev[sev] = c
    assert body["issues_by_severity"] == expected_sev
    assert body["issues_by_rule_type"] == FAULTS_DOC["summary"]["by_rule_type"]

    # 每条 issue 字段与证据核心计数
    seed_by_id = {r["id"]: r for r in SEED_RULES}
    for issue in body["issues"]:
        rule = seed_by_id[issue["rule_id"]]
        assert issue["run_id"] == body["run_id"]
        assert issue["rule_type"] == rule["rule_type"]
        assert issue["table"] == rule["table"]
        assert issue["column"] == rule["column"]
        assert issue["severity"] == rule["severity"]
        assert issue["title"] == rule["name"]
        assert isinstance(issue["description"], str) and issue["description"]
        assert isinstance(issue["suggestion"], str) and issue["suggestion"]
        assert issue["status"] == "open"
        assert ISO_RE.match(issue["created_at"])
        assert isinstance(issue["evidence_json"], dict)
        assert isinstance(issue["id"], int)
        assert set(issue.keys()) == {
            "id",
            "run_id",
            "rule_id",
            "rule_type",
            "table",
            "column",
            "severity",
            "title",
            "description",
            "evidence_json",
            "suggestion",
            "status",
            "created_at",
        }
        fault = FAULT_BY_RULE[issue["rule_id"]]
        expected_core = _strip_samples(fault["expected_evidence"])
        actual_core = _strip_samples(issue["evidence_json"])
        assert actual_core == expected_core, f"{issue['rule_id']} 证据不一致"
        # 样本字段上限
        ev = issue["evidence_json"]
        if "sample_rows" in ev:
            assert len(ev["sample_rows"]) <= 5
        if "sample_keys" in ev:
            assert len(ev["sample_keys"]) <= 10
        if "sample_values" in ev:
            assert len(ev["sample_values"]) <= 10
        if issue["rule_type"] == "row_volume":
            assert len(ev["months"]) == 25
            assert [a["month"] for a in ev["anomalies"]] == ["2026-09"]
            assert ev["latest_month_excluded"] == "2026-12"

    # 落库与查询一致性
    rid = body["run_id"]
    got = client.get(f"/api/health/runs/{rid}")
    assert got.status_code == 200
    assert got.json() == body

    runs = client.get("/api/health/runs")
    assert runs.status_code == 200
    runs_body = runs.json()
    assert runs_body["total"] == 1
    item = runs_body["items"][0]
    assert item["id"] == rid
    assert item["status"] == "completed"
    assert item["duration_ms"] == body["duration_ms"]
    assert item["rules_total"] == 25
    assert item["rules_passed"] == 7
    assert item["issues_total"] == 18
    assert item["issues_by_severity"] == body["issues_by_severity"]
    assert item["issues_by_rule_type"] == body["issues_by_rule_type"]
    assert item["started_at"] == body["started_at"]
    assert item["finished_at"] == body["finished_at"]
    assert "issues" not in item

    con = storage.get_meta_conn()
    try:
        assert con.execute("SELECT COUNT(*) FROM health_runs").fetchone()[0] == 1
        assert con.execute("SELECT COUNT(*) FROM health_issues").fetchone()[0] == 18
        assert con.execute("SELECT COUNT(*) FROM health_issues WHERE run_id = ?", [rid]).fetchone()[0] == 18
    finally:
        con.close()


def test_run_filters_disabled_and_history_pagination(client):
    # 不带请求体也能执行全部启用规则
    r_no_body = client.post("/api/health/run")
    assert r_no_body.status_code == 200
    assert r_no_body.json()["issues_total"] == 18
    first_run_id = r_no_body.json()["run_id"]

    # 按 rule_ids 子集
    r_sub = client.post("/api/health/run", json={"rule_ids": ["hr_uniq_cases_case_id"]})
    assert r_sub.status_code == 200
    sub = r_sub.json()
    assert sub["rules_total"] == 1
    assert sub["issues_total"] == 1
    assert sub["rules_passed"] == 0
    assert sub["issues"][0]["rule_id"] == "hr_uniq_cases_case_id"
    assert sub["issues_by_severity"] == {"high": 1}
    assert sub["issues_by_rule_type"] == {"uniqueness": 1}
    assert sub["run_id"] != first_run_id

    # 按 tables 过滤
    evals_rules = [r for r in SEED_RULES if r["table"] == "case_evals"]
    exp_issues = [r["id"] for r in evals_rules if r["id"] in TRIGGERED_IDS]
    r_tbl = client.post("/api/health/run", json={"tables": ["case_evals"]})
    assert r_tbl.status_code == 200
    tbl = r_tbl.json()
    assert tbl["rules_total"] == len(evals_rules)
    assert tbl["issues_total"] == len(exp_issues)
    assert tbl["rules_passed"] == len(evals_rules) - len(exp_issues)
    assert {it["rule_id"] for it in tbl["issues"]} == set(exp_issues)

    # rule_ids 与 tables 交集
    r_both = client.post(
        "/api/health/run",
        json={"rule_ids": ["hr_uniq_cases_case_id", "hr_enum_cases_apply_channel"], "tables": ["case_evals"]},
    )
    assert r_both.status_code == 400 and r_both.json()["code"] == "NO_RULES_MATCH"

    # 无匹配规则
    for payload in (
        {"rule_ids": ["not_exist_rule"]},
        {"rule_ids": []},
        {"tables": ["no_such_table"]},
        {"rule_ids": ["hr_uniq_cases_case_id"], "tables": ["case_evals"]},
    ):
        r_empty = client.post("/api/health/run", json=payload)
        assert r_empty.status_code == 400
        assert r_empty.json()["code"] == "NO_RULES_MATCH"
        assert set(r_empty.json().keys()) == {"code", "message"}

    # 停用规则：默认运行不执行；显式 rule_ids 指定即执行
    r_dis = client.put("/api/health/rules/hr_uniq_cases_case_id", json={"enabled": False})
    assert r_dis.status_code == 200 and r_dis.json()["enabled"] is False
    r_default = client.post("/api/health/run", json={})
    assert r_default.status_code == 200
    d = r_default.json()
    assert d["rules_total"] == 24
    assert d["issues_total"] == 17
    assert d["rules_passed"] == 7
    assert "hr_uniq_cases_case_id" not in {it["rule_id"] for it in d["issues"]}
    r_explicit = client.post("/api/health/run", json={"rule_ids": ["hr_uniq_cases_case_id"]})
    assert r_explicit.status_code == 200
    assert r_explicit.json()["issues_total"] == 1

    # 运行历史：按 id 降序 + 分页
    runs_all = client.get("/api/health/runs", params={"limit": 100}).json()
    total = runs_all["total"]
    assert total >= 5
    ids = [it["id"] for it in runs_all["items"]]
    assert ids == sorted(ids, reverse=True)
    page1 = client.get("/api/health/runs", params={"limit": 2, "offset": 0}).json()
    page2 = client.get("/api/health/runs", params={"limit": 2, "offset": 2}).json()
    assert page1["total"] == total
    assert len(page1["items"]) == 2 and len(page2["items"]) == 2
    assert {it["id"] for it in page1["items"]}.isdisjoint({it["id"] for it in page2["items"]})
    assert [it["id"] for it in page1["items"]] == ids[:2]
    assert [it["id"] for it in page2["items"]] == ids[2:4]

    # 分页参数校验
    assert client.get("/api/health/runs", params={"limit": 0}).status_code == 422
    assert client.get("/api/health/runs", params={"limit": 101}).status_code == 422
    assert client.get("/api/health/runs", params={"offset": -1}).status_code == 422

    # 不存在的运行
    r_404 = client.get("/api/health/runs/999999")
    assert r_404.status_code == 404
    assert r_404.json()["code"] == "RUN_NOT_FOUND"
    assert set(r_404.json().keys()) == {"code", "message"}


def test_export_html_and_json(client):
    run = client.post("/api/health/run", json={}).json()
    rid = run["run_id"]

    # 默认 format=html
    resp = client.get(f"/api/health/runs/{rid}/export")
    assert resp.status_code == 200
    assert resp.headers["content-type"].startswith("text/html")
    assert resp.headers["content-disposition"] == f'attachment; filename="health_report_{rid}.html"'
    html_text = resp.text
    assert '<html lang="zh-CN">' in html_text
    assert "数据体检报告" in html_text
    assert f"#{rid}" in html_text
    assert "问题清单" in html_text
    assert "修复建议" in html_text
    assert "证据" in html_text
    # 问题标题、规则 ID、证据计数出现在报告中
    assert run["issues"][0]["title"] in html_text
    assert run["issues"][0]["rule_id"] in html_text
    assert "duplicate_extra_rows" in html_text
    assert "80002" in html_text
    # 自包含：无外部资源、无脚本
    lower = html_text.lower()
    assert "<script" not in lower
    assert "http://" not in html_text and "https://" not in html_text
    assert "<link" not in lower
    assert "<style>" in html_text

    # format=html 显式
    resp_html = client.get(f"/api/health/runs/{rid}/export", params={"format": "html"})
    assert resp_html.status_code == 200
    assert resp_html.text == html_text

    # format=json：即 HealthReport JSON
    resp_json = client.get(f"/api/health/runs/{rid}/export", params={"format": "json"})
    assert resp_json.status_code == 200
    assert resp_json.headers["content-type"].startswith("application/json")
    assert (
        resp_json.headers["content-disposition"]
        == f'attachment; filename="health_report_{rid}.json"'
    )
    exported = resp_json.json()
    assert exported == client.get(f"/api/health/runs/{rid}").json()
    assert exported["issues_total"] == 18

    # 非法 format -> 400 INVALID_FORMAT
    r_bad = client.get(f"/api/health/runs/{rid}/export", params={"format": "pdf"})
    assert r_bad.status_code == 400
    assert r_bad.json()["code"] == "INVALID_FORMAT"
    assert set(r_bad.json().keys()) == {"code", "message"}
    # 运行不存在 -> 404 RUN_NOT_FOUND
    r_404 = client.get("/api/health/runs/999999/export", params={"format": "html"})
    assert r_404.status_code == 404
    assert r_404.json()["code"] == "RUN_NOT_FOUND"


def test_issue_status_update(client):
    run = client.post("/api/health/run", json={"rule_ids": ["hr_uniq_cases_case_id"]}).json()
    issue = run["issues"][0]
    iid = issue["id"]
    assert issue["status"] == "open"

    r = client.put(f"/api/health/issues/{iid}", json={"status": "ignored"})
    assert r.status_code == 200
    body = r.json()
    assert body["id"] == iid
    assert body["status"] == "ignored"
    assert body["rule_id"] == issue["rule_id"]
    assert body["evidence_json"] == issue["evidence_json"]
    assert set(body.keys()) == set(issue.keys())

    # 报告中状态同步更新
    report = client.get(f"/api/health/runs/{run['run_id']}").json()
    assert report["issues"][0]["status"] == "ignored"

    r2 = client.put(f"/api/health/issues/{iid}", json={"status": "resolved"})
    assert r2.status_code == 200 and r2.json()["status"] == "resolved"
    r3 = client.put(f"/api/health/issues/{iid}", json={"status": "open"})
    assert r3.status_code == 200 and r3.json()["status"] == "open"

    # 非法状态 -> 422 VALIDATION_ERROR
    r_bad = client.put(f"/api/health/issues/{iid}", json={"status": "bogus"})
    assert r_bad.status_code == 422
    assert r_bad.json()["code"] == "VALIDATION_ERROR"
    # 不存在 -> 404 ISSUE_NOT_FOUND
    r_404 = client.put("/api/health/issues/999999", json={"status": "ignored"})
    assert r_404.status_code == 404
    assert r_404.json()["code"] == "ISSUE_NOT_FOUND"


def _diff_rule_payload(rule_id="hr_custom_diff", threshold=0):
    return {
        "id": rule_id,
        "name": "对拍差异检查",
        "table": "cases",
        "column": None,
        "rule_type": "diff_consistency",
        "threshold": threshold,
        "params": {
            "side_a": {"type": "inline", "columns": ["k", "v"], "rows": [["a", 1], ["b", 2]]},
            "side_b": {"type": "inline", "columns": ["k", "v"], "rows": [["a", 1], ["c", 3]]},
            "keys": ["k"],
            "compare_columns": ["v"],
            "aggregations": [{"name": "总计", "dimensions": [], "measure": "v", "agg": "sum"}],
            "tolerance": {"abs": 0, "rel": 0},
            "sample_limit": 50,
        },
    }


def _fake_diff_module(run_diff_impl):
    fake = types.ModuleType("app.diff.engine")
    fake.run_diff = run_diff_impl  # type: ignore[attr-defined]
    return fake


def test_diff_consistency_success_and_threshold(client, monkeypatch):
    r = client.post("/api/health/rules", json=_diff_rule_payload())
    assert r.status_code == 201, r.text
    rule_id = r.json()["id"]
    assert rule_id == "hr_custom_diff"

    calls: list[dict] = []

    def fake_run_diff(request):
        calls.append(request)
        return {
            "id": 7,
            "name": "对拍差异检查",
            "status": "FAIL",
            "key_diff": {
                "only_in_a_count": 2,
                "only_in_b_count": 1,
                "common_count": 0,
                "only_in_a": [],
                "only_in_b": [],
            },
            "field_diff": {"common_rows": 0, "diff_rows": 1, "diff_rate": 0.0, "by_column": [], "samples": []},
            "aggregation_diff": [
                {"name": "总计", "diff_count": 2, "all_equal": False},
                {"name": "其他", "diff_count": 0, "all_equal": True},
            ],
            "summary": "行数 2 vs 2；结论 FAIL",
        }

    monkeypatch.setitem(sys.modules, "app.diff.engine", _fake_diff_module(fake_run_diff))

    resp = client.post("/api/health/run", json={"rule_ids": [rule_id]})
    assert resp.status_code == 200
    body = resp.json()
    assert body["rules_total"] == 1
    assert body["issues_total"] == 1
    assert body["rules_passed"] == 0
    assert "rule_errors" not in body
    issue = body["issues"][0]
    assert issue["rule_id"] == rule_id
    assert issue["rule_type"] == "diff_consistency"
    assert issue["table"] == "cases"
    assert issue["column"] is None
    assert issue["title"] == "对拍差异检查"
    ev = issue["evidence_json"]
    assert ev["diff_task_id"] == 7
    assert ev["status"] == "FAIL"
    assert ev["only_in_a_count"] == 2
    assert ev["only_in_b_count"] == 1
    assert ev["field_diff_rows"] == 1
    assert ev["aggregation_diff_count"] == 2
    assert ev["total_diff"] == 6
    assert ev["summary"] == "行数 2 vs 2；结论 FAIL"
    assert set(ev.keys()) == {
        "diff_task_id",
        "status",
        "only_in_a_count",
        "only_in_b_count",
        "field_diff_rows",
        "aggregation_diff_count",
        "total_diff",
        "summary",
    }
    assert "6" in issue["description"]
    assert issue["suggestion"]

    # 传给对拍引擎的是 DiffRequest（含 name 与 params 各字段）
    assert len(calls) == 1
    req = calls[0]
    assert req["name"] == "对拍差异检查"
    assert req["side_a"]["type"] == "inline"
    assert req["side_b"]["type"] == "inline"
    assert req["keys"] == ["k"]
    assert req["compare_columns"] == ["v"]
    assert req["aggregations"] == [{"name": "总计", "dimensions": [], "measure": "v", "agg": "sum"}]
    assert req["tolerance"] == {"abs": 0, "rel": 0}
    assert req["sample_limit"] == 50

    # 阈值 >= 差异总量：不触发
    r_thr = client.put(f"/api/health/rules/{rule_id}", json={"threshold": 6})
    assert r_thr.status_code == 200 and r_thr.json()["threshold"] == 6
    resp2 = client.post("/api/health/run", json={"rule_ids": [rule_id]})
    assert resp2.status_code == 200
    assert resp2.json()["issues_total"] == 0
    assert resp2.json()["rules_passed"] == 1

    # 阈值 5 < 6：触发
    client.put(f"/api/health/rules/{rule_id}", json={"threshold": 5})
    resp3 = client.post("/api/health/run", json={"rule_ids": [rule_id]})
    assert resp3.status_code == 200 and resp3.json()["issues_total"] == 1

    # PASS 结果：不触发
    def fake_pass(request):
        return {
            "id": 8,
            "status": "PASS",
            "key_diff": {"only_in_a_count": 0, "only_in_b_count": 0, "common_count": 2},
            "field_diff": {"common_rows": 2, "diff_rows": 0, "diff_rate": 0.0},
            "aggregation_diff": [{"name": "总计", "diff_count": 0, "all_equal": True}],
            "summary": "结论 PASS",
        }

    monkeypatch.setitem(sys.modules, "app.diff.engine", _fake_diff_module(fake_pass))
    client.put(f"/api/health/rules/{rule_id}", json={"threshold": 0})
    resp4 = client.post("/api/health/run", json={"rule_ids": [rule_id]})
    assert resp4.status_code == 200
    assert resp4.json()["issues_total"] == 0
    assert resp4.json()["rules_passed"] == 1


def test_diff_consistency_engine_failure_does_not_break_other_rules(client, monkeypatch):
    r = client.post("/api/health/rules", json=_diff_rule_payload(rule_id="hr_custom_diff_fail"))
    assert r.status_code == 201, r.text
    rule_id = r.json()["id"]

    # 1) 对拍引擎抛 ApiError（如请求非法）
    def fake_raise_api(request):
        raise ApiError("INVALID_DIFF_REQUEST", "对拍请求非法：测试异常", 400)

    monkeypatch.setitem(sys.modules, "app.diff.engine", _fake_diff_module(fake_raise_api))
    resp = client.post(
        "/api/health/run",
        json={"rule_ids": [rule_id, "hr_uniq_cases_case_id"]},
    )
    assert resp.status_code == 200
    body = resp.json()
    assert body["rules_total"] == 2
    assert body["issues_total"] == 1
    assert body["rules_passed"] == 0
    assert [it["rule_id"] for it in body["issues"]] == ["hr_uniq_cases_case_id"]
    assert len(body["rule_errors"]) == 1
    err = body["rule_errors"][0]
    assert err["rule_id"] == rule_id
    assert err["rule_type"] == "diff_consistency"
    assert err["table"] == "cases"
    assert "对拍引擎执行失败" in err["message"]
    assert "对拍请求非法：测试异常" in err["message"]
    assert "INVALID_DIFF_REQUEST" in err["message"]
    # 失败信息随报告落库，可再次读取
    got = client.get(f"/api/health/runs/{body['run_id']}")
    assert got.status_code == 200
    assert got.json() == body

    # 2) 对拍引擎模块不存在（ImportError）
    monkeypatch.setitem(sys.modules, "app.diff.engine", None)
    resp2 = client.post(
        "/api/health/run",
        json={"rule_ids": [rule_id, "hr_uniq_cases_case_id"]},
    )
    assert resp2.status_code == 200
    body2 = resp2.json()
    assert body2["issues_total"] == 1
    assert body2["rules_total"] == 2
    assert len(body2["rule_errors"]) == 1
    msg = body2["rule_errors"][0]["message"]
    assert "对拍引擎" in msg and ("尚未就绪" in msg or "app.diff.engine" in msg)

    # 3) 其他未知异常（RuntimeError）
    def fake_raise_runtime(request):
        raise RuntimeError("boom")

    monkeypatch.setitem(sys.modules, "app.diff.engine", _fake_diff_module(fake_raise_runtime))
    resp3 = client.post("/api/health/run", json={"rule_ids": [rule_id]})
    assert resp3.status_code == 200
    body3 = resp3.json()
    assert body3["issues_total"] == 0
    assert body3["rules_total"] == 1
    assert body3["rules_passed"] == 0
    assert len(body3["rule_errors"]) == 1
    assert "boom" in body3["rule_errors"][0]["message"]

    # 4) 导出 HTML 时包含规则执行失败说明
    exp = client.get(f"/api/health/runs/{body3['run_id']}/export", params={"format": "html"})
    assert exp.status_code == 200
    assert "规则执行失败说明" in exp.text
    assert "boom" in exp.text


def test_freshness_reference_date_override(client):
    """params.reference_date 可固定新鲜度基准日（默认不设时取运行当天）。"""
    r = client.post(
        "/api/health/rules",
        json={
            "id": "hr_custom_fresh_fixed",
            "name": "固定基准日新鲜度",
            "table": "case_evals",
            "column": "eval_time",
            "rule_type": "freshness",
            "threshold": 7,
            "params": {"reference_date": "2026-12-30"},
        },
    )
    assert r.status_code == 201, r.text
    resp = client.post("/api/health/run", json={"rule_ids": ["hr_custom_fresh_fixed"]})
    assert resp.status_code == 200
    body = resp.json()
    assert body["issues_total"] == 1
    ev = body["issues"][0]["evidence_json"]
    assert ev["reference_date"] == "2026-12-30"
    assert ev["stale_days"] == 45
    assert ev["max_time"] == "2026-11-15T16:00:00"
    assert ev["threshold_days"] == 7
