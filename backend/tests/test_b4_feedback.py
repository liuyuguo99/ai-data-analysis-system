"""B4 反馈闭环与评测测试（CONTRACT §4.6 / §5.7 / §10）。

覆盖：反馈创建校验与状态流转、resolution_note 必填、qa_history.feedback_status 同步、
create_eval_case 沉淀回归用例（fb_{id}/override/冲突）、反馈全流程（点踩→待修复→改口径→回归通过→fixed）、
eval_set 同步幂等与回填保留、eval_cases CRUD、评测判定各失败分支、baseline skipped 语义、
裸 LLM 基线（Mock Provider，不联网）、评测运行历史/详情。
"""
from __future__ import annotations

import copy
import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app import config, storage
from app.feedback import evaluator
from app.llm import LLMCallError
from app.main import create_app

PROJECT_ROOT = Path(__file__).resolve().parents[2]
EVAL_SET = json.loads((PROJECT_ROOT / "data" / "eval_set.json").read_text(encoding="utf-8"))
SEED_BY_ID = {c["id"]: c for c in EVAL_SET["cases"]}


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


def _ask(client, question: str) -> dict:
    resp = client.post("/api/nlq/ask", json={"question": question, "mode": "rule"})
    assert resp.status_code == 200, resp.text
    return resp.json()


# ---------------------------------------------------------------------------
# 反馈创建 / 列表 / 状态同步
# ---------------------------------------------------------------------------
def test_feedback_create_validation_list_and_qa_status_sync(client):
    ans = _ask(client, "上个月各区县的办件量是多少？")
    qa_id = ans["id"]

    # 点踩缺 error_type → 400 ERROR_TYPE_REQUIRED
    r = client.post("/api/feedback", json={"qa_id": qa_id, "rating": "down"})
    assert r.status_code == 400
    assert r.json()["code"] == "ERROR_TYPE_REQUIRED"
    assert set(r.json().keys()) == {"code", "message"}
    # 非法 error_type / rating → 422 VALIDATION_ERROR
    r = client.post(
        "/api/feedback", json={"qa_id": qa_id, "rating": "down", "error_type": "bogus"}
    )
    assert r.status_code == 422 and r.json()["code"] == "VALIDATION_ERROR"
    r = client.post("/api/feedback", json={"qa_id": qa_id, "rating": "meh"})
    assert r.status_code == 422 and r.json()["code"] == "VALIDATION_ERROR"
    # qa 不存在 → 404 QA_NOT_FOUND
    r = client.post(
        "/api/feedback", json={"qa_id": 999999, "rating": "down", "error_type": "other"}
    )
    assert r.status_code == 404 and r.json()["code"] == "QA_NOT_FOUND"

    # 点踩成功
    r = client.post(
        "/api/feedback",
        json={
            "qa_id": qa_id,
            "rating": "down",
            "error_type": "metric_wrong",
            "note": "办件量口径不对，应该排除已退回",
            "correct_value": "排除已退回后重新统计",
        },
    )
    assert r.status_code == 201
    fb = r.json()
    assert fb["id"] >= 1
    assert fb["qa_id"] == qa_id
    assert fb["question"] == "上个月各区县的办件量是多少？"
    assert fb["rating"] == "down"
    assert fb["error_type"] == "metric_wrong"
    assert fb["note"] == "办件量口径不对，应该排除已退回"
    assert fb["correct_value"] == "排除已退回后重新统计"
    assert fb["status"] == "open"
    assert fb["resolution_note"] is None
    assert fb["regression_case_id"] is None
    assert fb["created_at"] and fb["updated_at"]

    # qa_history.feedback_status 同步
    qa = client.get(f"/api/nlq/{qa_id}").json()
    assert qa["feedback_status"] == "down"
    hist = client.get("/api/nlq/history?feedback_status=down").json()
    assert any(item["id"] == qa_id for item in hist["items"])

    # 点赞（error_type 可空）→ status=fixed；feedback_status 以最新为准
    r2 = client.post("/api/feedback", json={"qa_id": qa_id, "rating": "up"})
    assert r2.status_code == 201
    fb_up = r2.json()
    assert fb_up["status"] == "fixed"
    assert fb_up["error_type"] is None
    assert client.get(f"/api/nlq/{qa_id}").json()["feedback_status"] == "up"

    # 列表筛选与排序（id 降序）
    lst = client.get("/api/feedback").json()
    assert lst["total"] == 2
    assert [i["id"] for i in lst["items"]] == [fb_up["id"], fb["id"]]
    assert client.get("/api/feedback?rating=down").json()["total"] == 1
    assert client.get("/api/feedback?rating=up").json()["total"] == 1
    assert client.get("/api/feedback?status=open").json()["items"][0]["id"] == fb["id"]
    assert client.get("/api/feedback?status=fixed").json()["items"][0]["id"] == fb_up["id"]
    assert client.get(f"/api/feedback?qa_id={qa_id}").json()["total"] == 2
    assert client.get("/api/feedback?status=rejected").json()["total"] == 0


def test_feedback_update_status_transitions_and_resolution_note(client):
    ans = _ask(client, "上个月各区县的办件量是多少？")
    fb = client.post(
        "/api/feedback",
        json={"qa_id": ans["id"], "rating": "down", "error_type": "number_wrong", "note": "数字不对"},
    ).json()
    fid = fb["id"]

    # open → fixing
    r = client.put(f"/api/feedback/{fid}", json={"status": "fixing"})
    assert r.status_code == 200 and r.json()["status"] == "fixing"
    # fixing → fixed 无 resolution_note → 400 RESOLUTION_NOTE_REQUIRED
    r = client.put(f"/api/feedback/{fid}", json={"status": "fixed"})
    assert r.status_code == 400 and r.json()["code"] == "RESOLUTION_NOTE_REQUIRED"
    # 空字符串也不允许
    r = client.put(f"/api/feedback/{fid}", json={"status": "fixed", "resolution_note": "   "})
    assert r.status_code == 400 and r.json()["code"] == "RESOLUTION_NOTE_REQUIRED"
    # rejected 带说明 → 成功
    r = client.put(
        f"/api/feedback/{fid}",
        json={"status": "rejected", "resolution_note": "不是口径问题，属于用户理解偏差"},
    )
    assert r.status_code == 200
    body = r.json()
    assert body["status"] == "rejected"
    assert body["resolution_note"] == "不是口径问题，属于用户理解偏差"
    assert body["note"] == "数字不对"  # 未传字段保持不变
    # 已有说明 → fixed 无需重复填写
    r = client.put(f"/api/feedback/{fid}", json={"status": "fixed"})
    assert r.status_code == 200 and r.json()["status"] == "fixed"
    assert r.json()["resolution_note"] == "不是口径问题，属于用户理解偏差"
    # 更新 error_type / note / correct_value
    r = client.put(
        f"/api/feedback/{fid}",
        json={"error_type": "misunderstood", "note": "补充说明", "correct_value": "正确值"},
    )
    assert r.status_code == 200
    assert r.json()["error_type"] == "misunderstood"
    assert r.json()["note"] == "补充说明"
    assert r.json()["correct_value"] == "正确值"
    # 非法枚举 / 不存在
    assert client.put(f"/api/feedback/{fid}", json={"status": "done"}).status_code == 422
    assert client.put(f"/api/feedback/{fid}", json={"error_type": "bad"}).status_code == 422
    missing = client.put("/api/feedback/999999", json={"status": "fixing"})
    assert missing.status_code == 404 and missing.json()["code"] == "FEEDBACK_NOT_FOUND"


# ---------------------------------------------------------------------------
# 反馈全流程：点踩 → 待修复 → 改口径（B2 API）→ 沉淀回归用例 → 回归通过 → fixed
# ---------------------------------------------------------------------------
def test_feedback_full_loop_with_metric_fix_and_regression(client):
    ans = _ask(client, "上个月办理中件数是多少？")
    qa_id = ans["id"]
    assert ans["answer_type"] == "answer"
    plan = ans["plan_used"]
    assert plan["metric_id"] == "m_pending_count"

    fb = client.post(
        "/api/feedback",
        json={
            "qa_id": qa_id,
            "rating": "down",
            "error_type": "number_wrong",
            "note": "办理中口径数字不对",
            "correct_value": "应只统计办理中且未撤销",
        },
    ).json()
    fid = fb["id"]
    assert fb["status"] == "open"
    # 待修复
    r = client.put(f"/api/feedback/{fid}", json={"status": "fixing"})
    assert r.status_code == 200 and r.json()["status"] == "fixing"

    # 改口径：走 B2 API 修订定义与别名（version + 1）
    metric = client.get("/api/metrics/m_pending_count").json()
    new_aliases = list(metric.get("aliases") or [])
    if "待办件数" not in new_aliases:
        new_aliases.append("待办件数")
    r = client.put(
        "/api/metrics/m_pending_count",
        json={
            "definition": (metric.get("definition") or "") + "（反馈修订：回归测试）",
            "aliases": new_aliases,
            "change_note": "反馈修订口径",
        },
    )
    assert r.status_code == 200, r.text
    assert r.json()["version"] == 2

    # 沉淀为回归评测用例
    r = client.put(f"/api/feedback/{fid}", json={"create_eval_case": True})
    assert r.status_code == 200, r.text
    upd = r.json()
    reg_id = upd["regression_case_id"]
    assert reg_id == f"fb_{fid}"

    cases = client.get("/api/eval/cases?source=feedback").json()
    assert cases["total"] == 1
    fc = cases["items"][0]
    assert fc["id"] == reg_id
    assert fc["question"] == "上个月办理中件数是多少？"
    assert fc["expected_behavior"] == "ask"
    assert fc["expected_intent"] == "ask_metric"
    assert fc["expected_metric_id"] == "m_pending_count"
    assert fc["expected_dimensions"] == (plan.get("dimensions") or [])
    assert fc["expected_filters"] == (plan.get("filters") or [])
    assert fc["expected_time_range"] == plan.get("time_range")
    assert fc["expected_granularity"] == plan.get("granularity")
    assert fc["expected_limit"] == plan.get("limit")
    assert fc["expected_sort"] is None
    assert "应只统计办理中且未撤销" in (fc["expected_note"] or "")
    assert "办理中口径数字不对" in (fc["expected_note"] or "")
    assert fc["source"] == "feedback"
    assert fc["active"] is True
    assert fc["feedback_id"] == fid
    assert fc["expected_answer"] is None

    # 重复沉淀 → 409 EVAL_CASE_EXISTS
    r = client.put(f"/api/feedback/{fid}", json={"create_eval_case": True})
    assert r.status_code == 409 and r.json()["code"] == "EVAL_CASE_EXISTS"

    # 回归评测：只跑该回归用例 → 通过
    run = client.post(
        "/api/eval/run",
        json={"mode": "rule", "case_ids": [reg_id]},
    )
    assert run.status_code == 201, run.text
    run_body = run.json()
    assert run_body["total_cases"] == 1
    assert run_body["passed_cases"] == 1
    assert run_body["accuracy"] == 1.0
    assert run_body["case_results"][0]["case_id"] == reg_id
    assert run_body["case_results"][0]["passed"] is True
    assert run_body["baseline_status"] == "skipped"
    assert run_body["baseline_note"] == "本次未请求基线对比"

    # 回归通过 → 置 fixed
    r = client.put(
        f"/api/feedback/{fid}",
        json={"status": "fixed", "resolution_note": "已修订口径定义并回归通过"},
    )
    assert r.status_code == 200
    assert r.json()["status"] == "fixed"
    assert r.json()["regression_case_id"] == reg_id
    assert r.json()["resolution_note"] == "已修订口径定义并回归通过"


def test_feedback_eval_case_custom_id_override_and_conflict(client):
    # 自定义 eval_case_id + expected_override
    ans = _ask(client, "上个月各区县的办件量是多少？")
    fb = client.post(
        "/api/feedback",
        json={"qa_id": ans["id"], "rating": "down", "error_type": "metric_wrong", "note": "口径应改为办结量"},
    ).json()
    fid = fb["id"]
    override_answer = {
        "columns": ["value"],
        "rows": [{"value": 1}],
        "row_count": 1,
    }
    r = client.put(
        f"/api/feedback/{fid}",
        json={
            "create_eval_case": True,
            "eval_case_id": "fb_custom_1",
            "expected_override": {
                "expected_metric_id": "m_completed_volume",
                "expected_sort": "value_desc",
                "expected_limit": 5,
                "expected_note": "覆盖说明",
                "expected_answer": override_answer,
            },
        },
    )
    assert r.status_code == 200, r.text
    assert r.json()["regression_case_id"] == "fb_custom_1"
    fc = next(
        item
        for item in client.get("/api/eval/cases?source=feedback").json()["items"]
        if item["id"] == "fb_custom_1"
    )
    assert fc["expected_metric_id"] == "m_completed_volume"
    assert fc["expected_sort"] == "value_desc"
    assert fc["expected_limit"] == 5
    assert fc["expected_note"] == "覆盖说明"
    assert fc["expected_answer"] == override_answer
    assert fc["expected_dimensions"] == ["region"]
    assert fc["expected_time_range"] == {"type": "last_month"}

    # 覆盖后的错误期望 → 回归失败，failure_reason 写明第一处失败原因
    run = client.post("/api/eval/run", json={"mode": "rule", "case_ids": ["fb_custom_1"]}).json()
    assert run["passed_cases"] == 0
    cr = run["case_results"][0]
    assert cr["passed"] is False
    assert cr["failure_reason"] and "m_completed_volume" in cr["failure_reason"]
    checks = {c["name"]: c for c in cr["checks"]}
    assert checks["metric_id"]["ok"] is False
    assert checks["sort"]["ok"] is False
    assert checks["limit"]["ok"] is False

    # 指定 id 冲突：先占用一个 eval_case id，再让反馈沉淀到该 id → 409
    pre = client.post(
        "/api/eval/cases",
        json={"id": "fb_conflict_pre", "question": "占位用例", "expected_behavior": "ask"},
    )
    assert pre.status_code == 201
    ans2 = _ask(client, "上个月收费总额是多少？")
    fb2 = client.post(
        "/api/feedback",
        json={"qa_id": ans2["id"], "rating": "down", "error_type": "other", "note": "冲突测试"},
    ).json()
    r = client.put(
        f"/api/feedback/{fb2['id']}",
        json={"create_eval_case": True, "eval_case_id": "fb_conflict_pre"},
    )
    assert r.status_code == 409 and r.json()["code"] == "EVAL_CASE_EXISTS"
    # 冲突时反馈未被改动
    fb2_after = next(
        item
        for item in client.get(f"/api/feedback?qa_id={ans2['id']}").json()["items"]
        if item["id"] == fb2["id"]
    )
    assert fb2_after["regression_case_id"] is None

    # expected_override 非法字段 / 非法取值
    r = client.put(
        f"/api/feedback/{fb2['id']}",
        json={"create_eval_case": True, "expected_override": {"question": "不允许"}},
    )
    assert r.status_code == 422
    r = client.put(
        f"/api/feedback/{fb2['id']}",
        json={"create_eval_case": True, "expected_override": {"expected_behavior": "bogus"}},
    )
    assert r.status_code == 422


# ---------------------------------------------------------------------------
# 评测用例：seed 同步幂等 / 回填保留 / CRUD
# ---------------------------------------------------------------------------
def test_eval_cases_seed_sync_idempotent_and_crud(client):
    r = client.get("/api/eval/cases?limit=100")
    assert r.status_code == 200
    body = r.json()
    assert body["total"] == 41
    assert len(body["items"]) == 41
    ids = [c["id"] for c in body["items"]]
    assert ids == sorted(ids)
    q01 = body["items"][0]
    assert q01["id"] == "q01"
    assert q01["source"] == "seed"
    assert q01["active"] is True
    assert q01["feedback_id"] is None
    assert q01["expected_candidates"] == []
    assert q01["expected_terms"] == []
    # 回填字段已入库
    assert isinstance(q01["expected_answer"], dict)
    assert q01["expected_answer"]["columns"] == ["region", "region_name", "value"]
    assert q01["expected_answer"]["row_count"] == 9
    assert len(q01["expected_answer"]["rows"]) == 9
    assert q01["expected_sql"] and q01["expected_sql"].upper().startswith("SELECT")
    # 所有 27 条 ask 用例均已回填 expected_answer / expected_sql
    ask_items = [c for c in body["items"] if c["expected_behavior"] == "ask"]
    assert len(ask_items) == 27
    assert all(c["expected_answer"] is not None and c["expected_sql"] for c in ask_items)
    non_ask = [c for c in body["items"] if c["expected_behavior"] != "ask"]
    assert len(non_ask) == 14
    assert all(c["expected_answer"] is None and c["expected_sql"] is None for c in non_ask)

    # 幂等：再次访问不重复插入
    assert client.get("/api/eval/cases?limit=100").json()["total"] == 41
    con = storage.get_meta_conn()
    try:
        assert con.execute("SELECT COUNT(*) FROM eval_cases").fetchone()[0] == 41
    finally:
        con.close()

    # 筛选
    assert client.get("/api/eval/cases?source=feedback").json()["total"] == 0
    assert client.get("/api/eval/cases?source=seed&limit=100").json()["total"] == 41
    assert client.get("/api/eval/cases?active=true&limit=100").json()["total"] == 41
    assert client.get("/api/eval/cases?active=false").json()["total"] == 0
    assert client.get("/api/eval/cases?source=bad").status_code == 422
    # 分页
    page = client.get("/api/eval/cases?limit=10&offset=10").json()
    assert page["total"] == 41 and len(page["items"]) == 10
    assert page["items"][0]["id"] == "q11"

    # 同步保留回填字段且不覆盖用户修改
    con = storage.get_meta_conn()
    try:
        con.execute(
            "UPDATE eval_cases SET expected_answer_json = NULL, expected_sql = NULL, active = 0 "
            "WHERE id = 'q02'"
        )
        con.commit()
    finally:
        con.close()
    after = client.get("/api/eval/cases?limit=100").json()
    q02 = next(c for c in after["items"] if c["id"] == "q02")
    assert q02["active"] is False  # 用户修改保留
    assert q02["expected_answer"] is not None and q02["expected_answer"]["row_count"] == 12
    assert q02["expected_sql"] and q02["expected_sql"].upper().startswith("SELECT")
    assert after["total"] == 41
    # 恢复
    assert client.put("/api/eval/cases/q02", json={"active": True}).status_code == 200

    # POST 新建（自动 id）
    r = client.post(
        "/api/eval/cases",
        json={
            "question": "自定义用例：上个月各区县的办件量是多少？",
            "expected_behavior": "ask",
            "expected_metric_id": "m_case_volume",
            "expected_dimensions": ["region"],
            "expected_time_range": {"type": "last_month"},
        },
    )
    assert r.status_code == 201
    created = r.json()
    assert created["id"].startswith("custom_")
    assert created["source"] == "seed"
    assert created["active"] is True
    assert created["expected_dimensions"] == ["region"]
    # 冲突 / 校验
    r = client.post("/api/eval/cases", json={"id": "q01", "question": "x", "expected_behavior": "ask"})
    assert r.status_code == 409 and r.json()["code"] == "EVAL_CASE_EXISTS"
    r = client.post("/api/eval/cases", json={"question": "x", "expected_behavior": "bogus"})
    assert r.status_code == 422 and r.json()["code"] == "VALIDATION_ERROR"
    r = client.post("/api/eval/cases", json={"expected_behavior": "ask"})
    assert r.status_code == 422
    r = client.post(
        "/api/eval/cases",
        json={"question": "x", "expected_behavior": "ask", "expected_sort": "up"},
    )
    assert r.status_code == 422
    r = client.post(
        "/api/eval/cases",
        json={"question": "x", "expected_behavior": "ask", "expected_limit": 0},
    )
    assert r.status_code == 422

    # PUT 部分更新
    r = client.put(
        f"/api/eval/cases/{created['id']}",
        json={"active": False, "expected_limit": 5, "expected_sort": "value_desc", "expected_note": "更新"},
    )
    assert r.status_code == 200
    upd = r.json()
    assert upd["active"] is False
    assert upd["expected_limit"] == 5
    assert upd["expected_sort"] == "value_desc"
    assert upd["expected_note"] == "更新"
    assert upd["expected_metric_id"] == "m_case_volume"  # 未传字段保持
    assert client.put("/api/eval/cases/nope_404", json={"active": True}).status_code == 404
    assert client.put("/api/eval/cases/nope_404", json={"active": True}).json()["code"] == "EVAL_CASE_NOT_FOUND"


# ---------------------------------------------------------------------------
# 评测判定各失败分支
# ---------------------------------------------------------------------------
def test_eval_judge_failure_branches(client):
    q01_ans = copy.deepcopy(SEED_BY_ID["q01"]["expected_answer"])
    base = {
        "question": "上个月各区县的办件量是多少？",
        "expected_behavior": "ask",
        "expected_intent": "ask_metric",
        "expected_metric_id": "m_case_volume",
        "expected_dimensions": ["region"],
        "expected_filters": [],
        "expected_time_range": {"type": "last_month"},
        "expected_granularity": None,
        "expected_limit": None,
        "expected_sort": None,
        "expected_answer": copy.deepcopy(q01_ans),
    }

    def create(case_id, **overrides):
        payload = {**copy.deepcopy(base), "id": case_id}
        payload.update(overrides)
        r = client.post("/api/eval/cases", json=payload)
        assert r.status_code == 201, f"{case_id}: {r.text}"
        return case_id

    wrong_answer = copy.deepcopy(q01_ans)
    wrong_answer["rows"][0]["value"] = wrong_answer["rows"][0]["value"] + 999

    ask_ids = [
        create("t_ask_ok"),
        create("t_metric", expected_metric_id="m_completed_volume"),
        create("t_dims", expected_dimensions=["dept"]),
        create("t_filters", expected_filters=[{"field": "region", "op": "eq", "value": "云河区"}]),
        create("t_time", expected_time_range={"type": "this_month"}),
        create("t_gran", expected_granularity="month"),
        create("t_limit", expected_limit=5),
        create("t_sort", expected_sort="value_desc"),
        create("t_result", expected_answer=wrong_answer),
        create(
            "t_result_rows",
            expected_answer={
                "columns": ["region", "region_name", "value"],
                "rows": q01_ans["rows"][:3],
                "row_count": 3,
            },
        ),
    ]
    clar_ids = [
        create(
            "t_clar_ok",
            question="上个月办了多少件？",
            expected_behavior="clarify",
            expected_intent="ask_metric",
            expected_metric_id=None,
            expected_dimensions=[],
            expected_time_range=None,
            expected_answer=None,
            expected_candidates=["m_case_volume"],
        ),
        create(
            "t_clar_cand",
            question="上个月办了多少件？",
            expected_behavior="clarify",
            expected_intent="ask_metric",
            expected_metric_id=None,
            expected_dimensions=[],
            expected_time_range=None,
            expected_answer=None,
            expected_candidates=["m_case_volume", "m_avg_duration"],
        ),
        create(
            "t_clar_behavior",
            expected_behavior="clarify",
            expected_intent="ask_metric",
            expected_metric_id=None,
            expected_dimensions=[],
            expected_time_range=None,
            expected_answer=None,
            expected_candidates=["m_case_volume"],
        ),
    ]
    explain_ids = [
        create(
            "t_explain_ok",
            question="办件质效和部门绩效考核有什么区别？",
            expected_behavior="explain",
            expected_intent="explain_concept",
            expected_metric_id=None,
            expected_dimensions=[],
            expected_time_range=None,
            expected_answer=None,
            expected_terms=["办件质效", "部门绩效考核"],
        ),
        create(
            "t_explain_terms",
            question="办件质效和部门绩效考核有什么区别？",
            expected_behavior="explain",
            expected_intent="explain_concept",
            expected_metric_id=None,
            expected_dimensions=[],
            expected_time_range=None,
            expected_answer=None,
            expected_terms=["办件质效", "不存在的术语"],
        ),
        create(
            "t_explain_behavior",
            question="办件质效和部门绩效考核有什么区别？",
            expected_behavior="ask",
            expected_metric_id="m_case_volume",
            expected_dimensions=[],
            expected_time_range=None,
            expected_answer=None,
        ),
    ]

    all_ids = ask_ids + clar_ids + explain_ids
    run = client.post("/api/eval/run", json={"mode": "rule", "case_ids": all_ids})
    assert run.status_code == 201, run.text
    body = run.json()
    assert body["total_cases"] == len(all_ids)
    by_id = {r["case_id"]: r for r in body["case_results"]}

    def assert_fail(case_id, check_name, reason_part):
        r = by_id[case_id]
        assert r["passed"] is False, case_id
        assert r["failure_reason"], case_id
        assert reason_part in r["failure_reason"], (case_id, r["failure_reason"])
        checks = {c["name"]: c for c in r["checks"]}
        assert check_name in checks, (case_id, list(checks))
        assert checks[check_name]["ok"] is False, case_id
        for c in r["checks"]:
            assert set(c.keys()) == {"name", "ok", "message"}

    def assert_pass(case_id):
        r = by_id[case_id]
        assert r["passed"] is True, (case_id, r["failure_reason"])
        assert r["failure_reason"] is None
        assert all(c["ok"] for c in r["checks"])
        return r

    r_ok = assert_pass("t_ask_ok")
    assert {c["name"] for c in r_ok["checks"]} == {
        "behavior",
        "metric_id",
        "dimensions",
        "filters",
        "time_range",
        "granularity",
        "limit",
        "result",
    }
    res_check = next(c for c in r_ok["checks"] if c["name"] == "result")
    assert res_check["message"] == "结果与参考值一致（9 行）"
    assert r_ok["actual_behavior"] == "ask"
    assert r_ok["actual_metric_id"] == "m_case_volume"
    assert r_ok["actual_answer"]["answer_type"] == "answer"
    assert r_ok["actual_answer"]["metric_id"] == "m_case_volume"
    assert r_ok["actual_answer"]["row_count"] == 9
    assert isinstance(r_ok["qa_id"], int)
    assert r_ok["expected_metric_id"] == "m_case_volume"

    assert_fail("t_metric", "metric_id", "期望口径 m_completed_volume")
    assert_fail("t_dims", "dimensions", "期望维度")
    assert_fail("t_filters", "filters", "期望筛选")
    assert_fail("t_time", "time_range", "期望时间范围")
    assert_fail("t_gran", "granularity", "期望粒度")
    assert_fail("t_limit", "limit", "期望 limit")
    assert_fail("t_sort", "sort", "期望排序方向")
    assert_fail("t_result", "result", "指标值不一致")
    assert_fail("t_result_rows", "result", "结果行数不一致")

    r_clar = assert_pass("t_clar_ok")
    assert r_clar["actual_behavior"] == "clarify"
    assert {c["name"] for c in r_clar["checks"]} == {
        "behavior",
        "ambiguity",
        "clarification_question",
        "candidates",
    }
    assert_fail("t_clar_cand", "candidates", "期望候选包含")
    assert_fail("t_clar_behavior", "behavior", "期望澄清反问")

    r_exp = assert_pass("t_explain_ok")
    assert r_exp["actual_behavior"] == "explain"
    assert {c["name"] for c in r_exp["checks"]} == {
        "behavior",
        "no_sql",
        "terms",
        "summary",
        "references",
    }
    assert_fail("t_explain_terms", "terms", "未覆盖期望术语")
    assert_fail("t_explain_behavior", "behavior", "期望问数答案")

    # by_behavior 统计（t_explain_behavior 的 expected_behavior 为 ask）
    bb = body["by_behavior"]
    assert bb["ask"] == {"total": len(ask_ids) + 1, "passed": 1}
    assert bb["clarify"] == {"total": len(clar_ids), "passed": 1}
    assert bb["explain"] == {"total": len(explain_ids) - 1, "passed": 1}
    assert body["passed_cases"] == 3
    assert body["accuracy"] == round(3 / len(all_ids), 4)

    # 直接单测 explain 分支：无 sql ok / summary / references 失败
    case = {"id": "x", "question": "q", "expected_behavior": "explain", "expected_terms": ["办件质效"]}
    fake_answer = {
        "id": 1,
        "answer_type": "answer",
        "intent": "explain_concept",
        "parser": "rule",
        "plan_used": {"intent": "explain_concept"},
        "summary": "",
        "table": None,
        "chart": None,
        "generated_sql": None,
        "validation": None,
        "metric_cards": [],
        "explanation": {"terms": [], "cited_metric_ids": [], "text": "", "citations": []},
        "latency_ms": 1,
    }
    res = evaluator.judge_case(case, fake_answer)
    assert res["passed"] is False
    checks = {c["name"]: c for c in res["checks"]}
    assert checks["behavior"]["ok"] is True
    assert checks["no_sql"]["ok"] is True
    assert checks["terms"]["ok"] is False
    assert checks["summary"]["ok"] is False
    assert checks["references"]["ok"] is False
    assert res["failure_reason"]


# ---------------------------------------------------------------------------
# 评测模式 / 基线 skipped / 全量 41 条 / 历史与详情 API
# ---------------------------------------------------------------------------
def test_eval_modes_baseline_skipped_full_run_and_runs_api(client):
    # 非法模式 / llm 未配置 → 400 INVALID_EVAL_MODE
    r = client.post("/api/eval/run", json={"mode": "bogus"})
    assert r.status_code == 400 and r.json()["code"] == "INVALID_EVAL_MODE"
    r = client.post("/api/eval/run", json={"mode": "llm"})
    assert r.status_code == 400 and r.json()["code"] == "INVALID_EVAL_MODE"
    assert set(r.json().keys()) == {"code", "message"}

    # baseline=true 且 provider=none → skipped，基线数字为 null（不得编造）
    r = client.post("/api/eval/run", json={"mode": "rule", "baseline": True, "case_ids": ["q08"]})
    assert r.status_code == 201
    b = r.json()
    assert b["mode"] == "rule" and b["model"] is None
    assert b["total_cases"] == 1 and b["passed_cases"] == 1 and b["accuracy"] == 1.0
    assert b["baseline_status"] == "skipped"
    assert b["baseline_total"] is None
    assert b["baseline_passed"] is None
    assert b["baseline_accuracy"] is None
    assert b["baseline_results"] is None
    assert "未配置 LLM（provider=none）" in b["baseline_note"]
    assert b["by_behavior"]["ask"] == {"total": 1, "passed": 1}
    assert b["by_behavior"]["clarify"] == {"total": 0, "passed": 0}

    # 全量 41 条规则模式（请求体 {} → 默认 rule，不跑基线）
    full = client.post("/api/eval/run", json={})
    assert full.status_code == 201
    run = full.json()
    assert run["id"] >= 1
    assert run["mode"] == "rule"
    assert run["model"] is None
    assert run["total_cases"] == 41
    assert run["passed_cases"] == 41
    assert run["accuracy"] == 1.0
    assert run["baseline_status"] == "skipped"
    assert run["baseline_note"] == "本次未请求基线对比"
    assert run["baseline_total"] is None and run["baseline_passed"] is None
    assert run["baseline_accuracy"] is None and run["baseline_results"] is None
    assert run["by_behavior"] == {
        "ask": {"total": 27, "passed": 27},
        "clarify": {"total": 4, "passed": 4},
        "explain": {"total": 10, "passed": 10},
    }
    assert len(run["case_results"]) == 41
    q01_res = next(r for r in run["case_results"] if r["case_id"] == "q01")
    assert q01_res["passed"] is True
    assert q01_res["actual_answer"] == {
        "answer_type": "answer",
        "metric_id": "m_case_volume",
        "row_count": 9,
    }
    for r_ in run["case_results"]:
        assert set(r_.keys()) >= {
            "case_id",
            "question",
            "expected_behavior",
            "actual_behavior",
            "expected_metric_id",
            "actual_metric_id",
            "passed",
            "checks",
            "failure_reason",
            "qa_id",
            "actual_answer",
            "latency_ms",
        }

    # 历史列表（摘要，不含 case_results）
    runs = client.get("/api/eval/runs?limit=10").json()
    assert runs["total"] == 2
    assert [i["id"] for i in runs["items"]] == [run["id"], b["id"]]
    item = runs["items"][0]
    assert set(item.keys()) == {
        "id",
        "mode",
        "model",
        "total_cases",
        "passed_cases",
        "accuracy",
        "baseline_status",
        "baseline_accuracy",
        "baseline_note",
        "created_at",
    }
    assert item["id"] == run["id"] and item["accuracy"] == 1.0
    # 详情
    detail = client.get(f"/api/eval/runs/{run['id']}").json()
    assert detail == run
    assert client.get("/api/eval/runs/999999").status_code == 404
    assert client.get("/api/eval/runs/999999").json()["code"] == "EVAL_RUN_NOT_FOUND"


# ---------------------------------------------------------------------------
# 裸 LLM 基线（Mock Provider，不联网）
# ---------------------------------------------------------------------------
class _FakeProvider:
    name = "openai_compatible"
    model = "mock-model"

    def __init__(self, handler):
        self.handler = handler
        self.calls: list[tuple[str, str]] = []

    def is_configured(self) -> bool:
        return True

    def chat_text(self, system_prompt: str, user_prompt: str, *, temperature: float = 0.0) -> str:
        self.calls.append((system_prompt, user_prompt))
        return self.handler(user_prompt)

    def chat_json(self, system_prompt: str, user_prompt: str, *, temperature: float = 0.0) -> dict:
        raise NotImplementedError


def _configure_llm(client):
    r = client.put(
        "/api/settings",
        json={
            "llm": {
                "provider": "openai_compatible",
                "base_url": "https://api.example.com/v1",
                "api_key": "sk-mock-1234",
                "model": "mock-model",
                "timeout_s": 5,
            }
        },
    )
    assert r.status_code == 200, r.text


def test_baseline_llm_mock_completed_guardrail_and_failed(client, monkeypatch):
    _configure_llm(client)
    v_q08 = SEED_BY_ID["q08"]["expected_answer"]["rows"][0]["value"]
    v_q24 = SEED_BY_ID["q24"]["expected_answer"]["rows"][0]["value"]

    def handler(user_prompt: str) -> str:
        if "云河区" in user_prompt:
            return f"```sql\nSELECT {v_q08} AS value\n```"
        return f"SELECT {v_q24 + 12345} AS value"

    fake = _FakeProvider(handler)
    monkeypatch.setattr(evaluator, "get_provider", lambda: fake)

    r = client.post(
        "/api/eval/run",
        json={"mode": "rule", "baseline": True, "case_ids": ["q08", "q24"]},
    )
    assert r.status_code == 201, r.text
    body = r.json()
    # 语义层仍为 rule 模式
    assert body["mode"] == "rule" and body["model"] is None
    assert body["passed_cases"] == 2 and body["accuracy"] == 1.0
    # 基线 completed
    assert body["baseline_status"] == "completed"
    assert body["baseline_total"] == 2
    assert body["baseline_passed"] == 1
    assert body["baseline_accuracy"] == 0.5
    assert "裸 LLM 直接写 SQL 基线" in body["baseline_note"]
    assert "mock-model" in body["baseline_note"]
    results = body["baseline_results"]
    assert isinstance(results, list) and len(results) == 2
    res_q08 = next(x for x in results if x["case_id"] == "q08")
    res_q24 = next(x for x in results if x["case_id"] == "q24")
    assert res_q08["passed"] is True
    assert res_q08["generated_sql"].startswith("SELECT")
    assert res_q08["checks"][1]["ok"] is True
    assert "结果与参考值一致" in res_q08["checks"][1]["message"]
    assert res_q24["passed"] is False
    assert "指标值不一致" in res_q24["failure_reason"]
    assert res_q24["qa_id"] is None and res_q24["actual_metric_id"] is None
    # 提示词只含库表结构与问题，不含口径定义/口径 ID
    assert len(fake.calls) == 2
    for system_prompt, user_prompt in fake.calls:
        combined = system_prompt + user_prompt
        assert "m_case_volume" not in combined
        assert "排除已撤销" not in combined
        assert "cases(" in user_prompt and "case_id" in user_prompt
    # 持久化后详情保留 baseline_results
    detail = client.get(f"/api/eval/runs/{body['id']}").json()
    assert detail["baseline_status"] == "completed"
    assert detail["baseline_results"] == results
    hist_item = client.get("/api/eval/runs").json()["items"][0]
    assert hist_item["baseline_status"] == "completed"
    assert hist_item["baseline_accuracy"] == 0.5

    # 护栏拦截：模型输出写操作 SQL → 该用例失败，基线仍为 completed
    fake2 = _FakeProvider(lambda _u: "DROP TABLE cases")
    monkeypatch.setattr(evaluator, "get_provider", lambda: fake2)
    r2 = client.post(
        "/api/eval/run",
        json={"mode": "rule", "baseline": True, "case_ids": ["q08"]},
    )
    assert r2.status_code == 201
    b2 = r2.json()
    assert b2["baseline_status"] == "completed"
    assert b2["baseline_total"] == 1 and b2["baseline_passed"] == 0
    br = b2["baseline_results"][0]
    assert br["passed"] is False
    assert "只读 SQL 护栏拦截" in br["failure_reason"]
    assert br["generated_sql"] == "DROP TABLE cases"

    # 多语句 SQL 同样被护栏拦截
    fake3 = _FakeProvider(lambda _u: "SELECT 1 AS value; DROP TABLE cases")
    monkeypatch.setattr(evaluator, "get_provider", lambda: fake3)
    r3 = client.post(
        "/api/eval/run",
        json={"mode": "rule", "baseline": True, "case_ids": ["q08"]},
    )
    assert r3.status_code == 201
    assert r3.json()["baseline_status"] == "completed"
    assert "只读 SQL 护栏拦截" in r3.json()["baseline_results"][0]["failure_reason"]

    # 模型调用失败 → baseline_status="failed" + baseline_note，数字为 null
    def boom(_u):
        raise LLMCallError("模型不可达（mock）")

    fake4 = _FakeProvider(boom)
    monkeypatch.setattr(evaluator, "get_provider", lambda: fake4)
    r4 = client.post(
        "/api/eval/run",
        json={"mode": "rule", "baseline": True, "case_ids": ["q08"]},
    )
    assert r4.status_code == 201
    b4 = r4.json()
    assert b4["baseline_status"] == "failed"
    assert "裸 LLM 基线调用失败" in b4["baseline_note"]
    assert "模型不可达（mock）" in b4["baseline_note"]
    assert b4["baseline_total"] is None
    assert b4["baseline_passed"] is None
    assert b4["baseline_accuracy"] is None
    assert b4["baseline_results"] is None
    # 语义层仍完成
    assert b4["passed_cases"] == 1 and b4["accuracy"] == 1.0
