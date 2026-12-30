"""B3 测试：NLQ 规则解析、时间范围、编译器、只读护栏、歧义、概念解释、历史与 LLM 路径。"""
from __future__ import annotations

import json
import re
from datetime import date

import pytest
from fastapi.testclient import TestClient

from app import config, storage
from app.api.errors import ApiError
from app.llm import LLMCallError
from app.main import create_app
from app.nlq import catalog, compiler, executor, parser_rule, service, validator
from app.nlq.time_range import (
    describe_time_range,
    get_as_of_date,
    resolve_time_range,
    sql_time_predicate,
)

TODAY = date(2026, 12, 30)


@pytest.fixture()
def isolated_meta_db(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "META_DB_PATH", tmp_path / "app.db")
    storage.init_meta_db()
    return tmp_path / "app.db"


@pytest.fixture()
def client(isolated_meta_db):
    app = create_app()
    with TestClient(app) as c:
        yield c


def _write_guardrails(max_rows: int | None = None, query_timeout_s: int = 15) -> None:
    con = storage.get_meta_conn()
    try:
        current = storage.get_guardrail_settings(con)
        if max_rows is not None:
            current["max_rows"] = max_rows
        current["query_timeout_s"] = query_timeout_s
        storage.write_setting(con, "guardrails", current)
        con.commit()
    finally:
        con.close()


def _parse_rule(question: str) -> dict:
    active = catalog.load_active_metrics()
    glossary = catalog.load_glossary()
    return parser_rule.parse_rule_question(question, active, glossary, TODAY)


def _metrics_by_id() -> dict[str, dict]:
    return catalog.load_all_metrics()


# ---------------------------------------------------------------------------
# 时间范围
# ---------------------------------------------------------------------------
def test_time_range_resolution_and_invalid():
    assert resolve_time_range(None, today=TODAY) is None
    assert resolve_time_range({"type": "last_month"}, today=TODAY) == ("2026-11-01", "2026-11-30")
    assert resolve_time_range({"type": "this_month"}, today=TODAY) == ("2026-12-01", "2026-12-30")
    assert resolve_time_range({"type": "this_year"}, today=TODAY) == ("2026-01-01", "2026-12-30")
    assert resolve_time_range({"type": "last_n_months", "n": 1}, today=TODAY) == ("2026-12-01", "2026-12-30")
    assert resolve_time_range({"type": "last_n_months", "n": 3}, today=TODAY) == ("2026-10-01", "2026-12-30")
    assert resolve_time_range({"type": "last_n_months", "n": 24}, today=TODAY) == ("2025-01-01", "2026-12-30")
    assert resolve_time_range({"type": "custom", "start": "2026-01-01", "end": "2026-03-31"}, today=TODAY) == (
        "2026-01-01",
        "2026-03-31",
    )
    # 省略 type 的 {start,end} 等价 custom
    assert resolve_time_range({"start": "2026-01-01", "end": "2026-01-31"}, today=TODAY) == (
        "2026-01-01",
        "2026-01-31",
    )
    # 跨年月份边界
    assert resolve_time_range({"type": "last_month"}, today=date(2026, 1, 15)) == ("2025-12-01", "2025-12-31")

    for bad in (
        {"type": "last_n_months", "n": 0},
        {"type": "last_n_months", "n": 25},
        {"type": "last_n_months", "n": "3"},
        {"type": "unknown"},
        {"type": "custom", "start": "2026-03-01", "end": "2026-01-01"},
        {"type": "custom", "start": "2026-13-01", "end": "2026-13-02"},
    ):
        with pytest.raises(ValueError):
            resolve_time_range(bad, today=TODAY)

    assert describe_time_range({"type": "last_month"}, today=TODAY) == "上个月（2026-11-01 至 2026-11-30）"
    assert describe_time_range({"type": "this_year"}, today=TODAY) == "今年（2026-01-01 至 2026-12-30）"
    assert describe_time_range({"type": "last_n_months", "n": 3}, today=TODAY) == "最近3个月（2026-10-01 至 2026-12-30）"
    assert describe_time_range(None, today=TODAY) == "全部时间"

    pred = sql_time_predicate("cases.accept_time", {"type": "last_month"}, today=TODAY)
    assert "cases.accept_time >= TIMESTAMP '2026-11-01 00:00:00'" in pred
    assert "cases.accept_time < TIMESTAMP '2026-12-01 00:00:00'" in pred
    with pytest.raises(ValueError):
        sql_time_predicate("cases.accept_time; drop", {"type": "last_month"}, today=TODAY)


def test_as_of_date_from_demo_meta():
    # 演示库 demo_meta.as_of_date = 2026-12-30
    assert get_as_of_date() == date(2026, 12, 30)


# ---------------------------------------------------------------------------
# 规则解析
# ---------------------------------------------------------------------------
def test_rule_parser_alias_dimensions_filters_sort_limit(isolated_meta_db):
    r = _parse_rule("上个月各区县的办件量是多少？")
    plan = r["plan"]
    assert plan["metric_id"] == "m_case_volume"
    assert plan["dimensions"] == ["region"]
    assert plan["filters"] == []
    assert plan["time_range"] == {"type": "last_month"}
    assert plan["granularity"] is None and plan["limit"] is None and plan["sort"] is None

    plan = _parse_rule("最近3个月每个月的收件量是多少？")["plan"]
    assert plan["metric_id"] == "m_case_volume"
    assert plan["time_range"] == {"type": "last_n_months", "n": 3}
    assert plan["granularity"] == "month"

    plan = _parse_rule("今年每个月的办件量趋势如何？")["plan"]
    assert plan["time_range"] == {"type": "this_year"}
    assert plan["granularity"] == "month"

    plan = _parse_rule("上个月云河区的办件量是多少？")["plan"]
    assert plan["filters"] == [{"field": "region", "op": "eq", "value": "云河区"}]
    assert plan["dimensions"] == []

    plan = _parse_rule("上个月市场准入科的办件量是多少？")["plan"]
    assert plan["filters"] == [{"field": "dept", "op": "eq", "value": "市场准入科"}]

    plan = _parse_rule("上个月网上大厅渠道的办件量是多少？")["plan"]
    assert plan["filters"] == [{"field": "channel", "op": "eq", "value": "网上大厅"}]
    assert plan["dimensions"] == []

    # 固定过滤口径陷阱：不额外产生用户筛选
    plan = _parse_rule("今年法人办件量是多少？")["plan"]
    assert plan["metric_id"] == "m_legal_person_volume"
    assert plan["filters"] == []
    plan = _parse_rule("上个月线下窗口办件量是多少？")["plan"]
    assert plan["metric_id"] == "m_offline_window_volume"
    assert plan["filters"] == []

    # 按维度分组
    assert _parse_rule("今年按事项类型的办件量分布")["plan"]["dimensions"] == ["item_type"]
    assert _parse_rule("上个月按申请渠道的办件量是多少？")["plan"]["dimensions"] == ["channel"]
    assert _parse_rule("上个月各部门的结件量是多少？")["plan"]["dimensions"] == ["dept"]

    # 排序与 TopN
    plan = _parse_rule("上个月办件量最高的5个部门是哪些？")["plan"]
    assert plan["dimensions"] == ["dept"]
    assert plan["sort"] == {"field": "value", "direction": "desc"}
    assert plan["limit"] == 5
    plan = _parse_rule("上个月结件量最低的3个部门是哪些？")["plan"]
    assert plan["metric_id"] == "m_completed_volume"
    assert plan["sort"] == {"field": "value", "direction": "asc"}
    assert plan["limit"] == 3
    plan = _parse_rule("今年各区的办件量排名")["plan"]
    assert plan["sort"] == {"field": "value", "direction": "desc"}
    assert plan["limit"] is None

    # 季度 custom 范围
    plan = _parse_rule("今年一季度各区县的办件量是多少？")["plan"]
    assert plan["time_range"] == {"type": "custom", "start": "2026-01-01", "end": "2026-03-31"}
    assert plan["dimensions"] == ["region"]

    # 别名同义
    assert _parse_rule("今年各区按时办结率是多少？")["plan"]["metric_id"] == "m_on_time_rate"
    assert _parse_rule("上个月超期件数是多少？")["plan"]["metric_id"] == "m_overdue_count"
    assert _parse_rule("上个月办理中件数是多少？")["plan"]["metric_id"] == "m_pending_count"
    assert _parse_rule("今年各区县的满意度平均分是多少？")["plan"]["metric_id"] == "m_avg_satisfaction"

    # 仅允许 active 口径：停用后不再命中
    con = storage.get_meta_conn()
    try:
        con.execute("UPDATE metrics SET status = 'disabled' WHERE id = 'm_case_volume'")
        con.commit()
    finally:
        con.close()
    r = _parse_rule("上个月各区县的办件量是多少？")
    assert r["plan"]["metric_id"] is None
    assert r["plan"]["ambiguity"]["detected"] is True


def test_plan_validation_rules(isolated_meta_db):
    metrics = _metrics_by_id()
    ok_plan = validator.normalize_plan(
        {
            "intent": "ask_metric",
            "metric_id": "m_case_volume",
            "dimensions": ["region", "region"],
            "filters": [{"field": "region", "op": "eq", "value": "云河区"}],
            "time_range": {"type": "last_month"},
            "granularity": None,
            "limit": 10,
            "sort": {"field": "value", "direction": "desc"},
            "ambiguity": {"detected": False, "question": None, "candidates": []},
        },
        metrics,
        today=TODAY,
    )
    assert ok_plan["dimensions"] == ["region"]
    assert ok_plan["metric_name"] == "办件量"
    assert ok_plan["time_range"] == {"type": "last_month"}

    # 不存在的口径 / 非 active 口径
    with pytest.raises(validator.PlanValidationError) as e1:
        validator.normalize_plan(
            {"intent": "ask_metric", "metric_id": "m_not_exist", "dimensions": [], "filters": []},
            metrics,
            today=TODAY,
        )
    assert e1.value.code == "METRIC_NOT_FOUND"

    con = storage.get_meta_conn()
    try:
        con.execute(
            "INSERT INTO metrics (id, name, status, created_at, updated_at) "
            "VALUES ('m_disabled_test', '停用测试口径', 'disabled', '2026-12-30T00:00:00', '2026-12-30T00:00:00')"
        )
        con.commit()
    finally:
        con.close()
    metrics = _metrics_by_id()
    with pytest.raises(validator.PlanValidationError) as e2:
        validator.normalize_plan(
            {"intent": "ask_metric", "metric_id": "m_disabled_test", "dimensions": [], "filters": []},
            metrics,
            today=TODAY,
        )
    assert e2.value.code == "METRIC_DISABLED"

    # 非法维度 / 筛选 / 时间 / 排序
    for bad in (
        {"intent": "ask_metric", "metric_id": "m_case_volume", "dimensions": ["not_a_dim"], "filters": []},
        {"intent": "ask_metric", "metric_id": "m_case_volume", "dimensions": [], "filters": [{"field": "region", "op": "like", "value": "x"}]},
        {"intent": "ask_metric", "metric_id": "m_case_volume", "dimensions": [], "filters": [], "time_range": {"type": "last_n_months", "n": 99}},
        {"intent": "ask_metric", "metric_id": "m_case_volume", "dimensions": [], "filters": [], "granularity": "week"},
        {"intent": "ask_metric", "metric_id": "m_case_volume", "dimensions": [], "filters": [], "limit": 0},
        {"intent": "ask_metric", "metric_id": "m_case_volume", "dimensions": [], "filters": [], "sort": {"field": "name", "direction": "desc"}},
        {"intent": "ask_metric", "metric_id": "m_case_volume", "dimensions": [], "filters": [], "ambiguity": {"detected": True, "question": "?", "candidates": [{"metric_id": "m_not_exist"}]}},
    ):
        with pytest.raises(validator.PlanValidationError):
            validator.normalize_plan(bad, metrics, today=TODAY)


# ---------------------------------------------------------------------------
# 确定性编译器
# ---------------------------------------------------------------------------
def test_compiler_sql_structure(isolated_meta_db):
    metrics = _metrics_by_id()
    m = metrics["m_case_volume"]
    plan = validator.normalize_plan(
        {
            "intent": "ask_metric",
            "metric_id": "m_case_volume",
            "dimensions": ["region"],
            "filters": [],
            "time_range": {"type": "last_month"},
            "granularity": None,
            "limit": None,
            "sort": None,
        },
        metrics,
        today=TODAY,
    )
    compiled = compiler.compile_sql(m, plan, guardrails={"max_rows": 1000}, today=TODAY)
    sql = compiled["sql"]
    assert sql.startswith("SELECT dim_region.region_code AS region, dim_region.region_name AS region_name, COUNT(*) AS value FROM cases")
    assert "LEFT JOIN dim_region ON cases.region_code = dim_region.region_code" in sql
    assert "WHERE cases.case_status <> '已撤销'" in sql
    assert "cases.accept_time >= TIMESTAMP '2026-11-01 00:00:00'" in sql
    assert "cases.accept_time < TIMESTAMP '2026-12-01 00:00:00'" in sql
    assert "GROUP BY 1, 2" in sql
    assert "ORDER BY region ASC NULLS LAST, region_name ASC NULLS LAST" in sql
    assert sql.endswith("LIMIT 1001")
    assert [c["name"] for c in compiled["columns"]] == ["region", "region_name", "value"]
    assert compiled["columns"][1]["label"] == "区县名称"
    assert compiled["columns"][2]["unit"] == "件"
    assert compiled["effective_limit"] == 1000
    assert compiled["fixed_filter_messages"] == ["排除已撤销办件"]

    # 执行结果：9 组（含 NULL 组）
    res = executor.execute_readonly_sql(sql)
    assert res["row_count"] == 9
    assert res["columns"] == ["region", "region_name", "value"]

    # 评价口径跨表：base_joins INNER JOIN cases；维度 JOIN 去重不重复 LEFT JOIN cases
    m_eval = metrics["m_avg_satisfaction"]
    plan_eval = validator.normalize_plan(
        {
            "intent": "ask_metric",
            "metric_id": "m_avg_satisfaction",
            "dimensions": ["region"],
            "filters": [],
            "time_range": {"type": "this_year"},
        },
        metrics,
        today=TODAY,
    )
    sql_eval = compiler.compile_sql(m_eval, plan_eval, guardrails={"max_rows": 1000}, today=TODAY)["sql"]
    assert "FROM case_evals INNER JOIN cases ON case_evals.case_id = cases.case_id" in sql_eval
    assert "LEFT JOIN dim_region ON cases.region_code = dim_region.region_code" in sql_eval
    assert "LEFT JOIN cases" not in sql_eval
    assert sql_eval.count("JOIN cases") == 1
    assert "case_evals.eval_time >= TIMESTAMP '2026-01-01 00:00:00'" in sql_eval
    res_eval = executor.execute_readonly_sql(sql_eval)
    assert res_eval["row_count"] == 9

    # 排序 + limit：SQL 取 limit+1 探测截断
    plan_top = validator.normalize_plan(
        {
            "intent": "ask_metric",
            "metric_id": "m_case_volume",
            "dimensions": ["dept"],
            "filters": [],
            "time_range": {"type": "last_month"},
            "limit": 5,
            "sort": {"field": "value", "direction": "desc"},
        },
        metrics,
        today=TODAY,
    )
    c_top = compiler.compile_sql(m, plan_top, guardrails={"max_rows": 1000}, today=TODAY)
    assert "ORDER BY value DESC NULLS LAST, dept ASC NULLS LAST, dept_name ASC NULLS LAST" in c_top["sql"]
    assert c_top["sql"].endswith("LIMIT 6")
    assert c_top["effective_limit"] == 5

    # plan.limit 超过 max_rows 时受护栏约束
    plan_top["limit"] = 500
    c_cap = compiler.compile_sql(m, plan_top, guardrails={"max_rows": 100}, today=TODAY)
    assert c_cap["effective_limit"] == 100
    assert c_cap["sql"].endswith("LIMIT 101")

    # 粒度 month -> period 列
    plan_month = validator.normalize_plan(
        {
            "intent": "ask_metric",
            "metric_id": "m_case_volume",
            "dimensions": [],
            "filters": [],
            "time_range": {"type": "this_year"},
            "granularity": "month",
        },
        metrics,
        today=TODAY,
    )
    c_month = compiler.compile_sql(m, plan_month, guardrails={"max_rows": 1000}, today=TODAY)
    assert "strftime(cases.accept_time, '%Y-%m') AS period" in c_month["sql"]
    assert "GROUP BY 1" in c_month["sql"]
    assert "ORDER BY period ASC NULLS LAST" in c_month["sql"]
    assert c_month["columns"][0] == {"name": "period", "label": "月份", "type": "string", "unit": None}


def test_compiler_user_filters_and_literal_escaping(isolated_meta_db):
    metrics = _metrics_by_id()
    m = metrics["m_case_volume"]
    plan = validator.normalize_plan(
        {
            "intent": "ask_metric",
            "metric_id": "m_case_volume",
            "dimensions": [],
            "filters": [{"field": "region", "op": "eq", "value": "云河区"}],
            "time_range": {"type": "last_month"},
        },
        metrics,
        today=TODAY,
    )
    c = compiler.compile_sql(m, plan, guardrails={"max_rows": 1000}, today=TODAY)
    assert "LEFT JOIN dim_region" in c["sql"]
    assert "(dim_region.region_name = '云河区' OR dim_region.region_code = '云河区')" in c["sql"]
    assert "GROUP BY" not in c["sql"]
    res = executor.execute_readonly_sql(c["sql"])
    assert res["row_count"] == 1
    expected = executor.execute_readonly_sql(
        "SELECT COUNT(*) AS cnt FROM cases WHERE case_status <> '已撤销' AND region_code = 'QC01' "
        "AND accept_time >= TIMESTAMP '2026-11-01 00:00:00' AND accept_time < TIMESTAMP '2026-12-01 00:00:00'"
    )["rows"][0][0]
    assert res["rows"][0][0] == expected

    # 单引号注入值被转义为字面量，不会破坏 SQL 结构
    evil = "x' OR 1=1 --"
    plan_evil = {
        "intent": "ask_metric",
        "metric_id": "m_case_volume",
        "dimensions": [],
        "filters": [{"field": "channel", "op": "eq", "value": evil}],
        "time_range": {"type": "last_month"},
        "granularity": None,
        "limit": None,
        "sort": None,
    }
    c_evil = compiler.compile_sql(m, plan_evil, guardrails={"max_rows": 1000}, today=TODAY)
    assert "'x'' OR 1=1 --'" in c_evil["sql"]
    # 字面量内的 -- 不算注释，护栏应放行且返回 0 行
    executor.validate_read_only_sql(c_evil["sql"])
    res_evil = executor.execute_readonly_sql(c_evil["sql"])
    assert res_evil["row_count"] == 1
    assert res_evil["rows"][0][0] == 0

    # in / between / is_null 编译
    plan_in = {
        "intent": "ask_metric",
        "metric_id": "m_case_volume",
        "dimensions": [],
        "filters": [
            {"field": "channel", "op": "in", "value": ["APP", "网上大厅"]},
            {"field": "dept", "op": "not_null", "value": None},
        ],
        "time_range": None,
        "granularity": None,
        "limit": None,
        "sort": None,
    }
    c_in = compiler.compile_sql(m, plan_in, guardrails={"max_rows": 1000}, today=TODAY)
    assert "cases.apply_channel IN ('APP', '网上大厅')" in c_in["sql"]
    assert "dim_department.dept_code IS NOT NULL" in c_in["sql"]
    assert "WHERE" in c_in["sql"] and "TIMESTAMP" not in c_in["sql"]


# ---------------------------------------------------------------------------
# 只读护栏与执行器
# ---------------------------------------------------------------------------
@pytest.mark.parametrize(
    "bad_sql",
    [
        "",
        "   ",
        "DELETE FROM cases",
        "DROP TABLE cases",
        "UPDATE cases SET case_status = 'x'",
        "INSERT INTO cases (case_id) VALUES ('x')",
        "CREATE TABLE evil (a INT)",
        "ALTER TABLE cases ADD COLUMN x INT",
        "PRAGMA table_info('cases')",
        "COPY cases TO 'out.csv'",
        "ATTACH 'other.db' AS other",
        "TRUNCATE TABLE cases",
        "VACUUM",
        "LOAD httpfs",
        "SELECT 1; DROP TABLE cases",
        "SELECT 1; SELECT 2",
        "SELECT * FROM cases; DELETE FROM cases",
        "SELECT * FROM cases -- comment",
        "SELECT 1 /* comment */",
        "SELECT * FROM cases /* hi */; DROP TABLE x",
        "WITH x AS (SELECT 1) DELETE FROM cases",
        "SELECT * FROM cases INTO new_table",
        "SELECT 'unterminated FROM cases",
    ],
)
def test_guardrails_reject_unsafe_sql(bad_sql):
    with pytest.raises(ApiError) as exc:
        executor.validate_read_only_sql(bad_sql)
    assert exc.value.code == "SQL_NOT_ALLOWED"
    assert exc.value.status_code == 400


@pytest.mark.parametrize(
    "ok_sql",
    [
        "SELECT 1",
        "SELECT 1;",
        "  SELECT 1 ;  ",
        "WITH x AS (SELECT 1 AS a) SELECT a FROM x",
        "SELECT '--not a comment' AS s",
        "SELECT '; DROP TABLE cases;' AS s",
        "SELECT 'it''s' AS s",
    ],
)
def test_guardrails_allow_readonly_sql(ok_sql):
    assert executor.validate_read_only_sql(ok_sql) == ok_sql


def test_executor_readonly_and_max_fetch_rows():
    res = executor.execute_readonly_sql("SELECT COUNT(*) AS cnt FROM cases")
    assert res["columns"] == ["cnt"]
    assert res["rows"] == [[80002]]
    assert res["row_count"] == 1
    assert res["elapsed_ms"] >= 0

    with pytest.raises(ApiError) as exc:
        executor.execute_readonly_sql("SELECT * FROM dim_region", max_fetch_rows=3)
    assert exc.value.code == "SQL_NOT_ALLOWED"

    with pytest.raises(ApiError) as exc2:
        executor.execute_readonly_sql("SELECT * FROM no_such_table_xyz")
    assert exc2.value.code == "SQL_EXECUTION_ERROR"


def test_executor_timeout_interrupt():
    with pytest.raises(ApiError) as exc:
        executor.execute_readonly_sql(
            "SELECT SUM(a.x * b.x) AS s FROM range(500000) a(x), range(50000) b(x)",
            timeout_s=0.1,
        )
    assert exc.value.code == "SQL_TIMEOUT"
    assert exc.value.status_code == 400
    assert "超时" in exc.value.message


# ---------------------------------------------------------------------------
# 服务全流程：歧义 / 概念解释 / 截断 / 历史
# ---------------------------------------------------------------------------
def test_ambiguity_clarifications(isolated_meta_db):
    expected = {
        "上个月办了多少件？": ("ask_metric", {"m_case_volume", "m_completed_volume"}, "multiple_metrics"),
        "超期情况怎么样？": ("ask_metric", {"m_overdue_count", "m_overdue_rate"}, "multiple_metrics"),
        "各区的满意度怎么样？": ("ask_metric", {"m_avg_satisfaction", "m_good_rate"}, "multiple_metrics"),
        "今年办件质效怎么样？": (
            "ask_metric",
            {"m_on_time_rate", "m_avg_duration", "m_overdue_rate", "m_avg_satisfaction"},
            "concept_too_broad",
        ),
    }
    for question, (intent, cand_ids, reason) in expected.items():
        ans = service.ask_question(question, "rule")
        assert ans["answer_type"] == "clarification"
        assert ans["intent"] == intent
        assert ans["table"] is None and ans["chart"] is None and ans["validation"] is None
        assert ans["generated_sql"] is None and ans["metric_cards"] == [] and ans["explanation"] is None
        plan = ans["plan_used"]
        assert plan["ambiguity"]["detected"] is True
        assert plan["ambiguity"]["question"] == ans["clarification"]["question"]
        assert ans["clarification"]["question"]
        assert ans["clarification"]["reason"] == reason
        got_ids = {c["metric_id"] for c in ans["clarification"]["candidates"]}
        assert cand_ids.issubset(got_ids)
        for c in ans["clarification"]["candidates"]:
            assert {"metric_id", "name", "time_field", "definition_summary", "reason"} <= set(c.keys())
        assert ans["summary"] == ans["clarification"]["question"]
        # 未执行 SQL、未产生记录在 qa_history 中为 clarification
        detail = service.get_answer(ans["id"])
        assert detail["answer_type"] == "clarification"

    # 超出范围 → unsupported
    ans = service.ask_question("帮我订一张明天去北京的机票", "rule")
    assert ans["answer_type"] == "clarification"
    assert ans["intent"] == "other"
    assert ans["clarification"]["reason"] == "unsupported"
    assert ans["clarification"]["candidates"] == []
    assert ans["plan_used"]["ambiguity"]["detected"] is True


def test_concept_explanations(isolated_meta_db):
    ans = service.ask_question("办件质效和部门绩效考核有什么区别？", "rule")
    assert ans["answer_type"] == "answer" and ans["intent"] == "explain_concept"
    assert ans["table"] is None and ans["generated_sql"] is None and ans["validation"] is None
    assert ans["chart"] is None and ans["clarification"] is None
    exp = ans["explanation"]
    assert [t["term"] for t in exp["terms"]] == ["办件质效", "部门绩效考核"]
    assert {"m_on_time_rate", "m_avg_duration", "m_overdue_rate", "m_avg_satisfaction"} <= set(exp["cited_metric_ids"])
    assert len(ans["metric_cards"]) == len(exp["cited_metric_ids"])
    assert all(c["status"] == "active" and "definition" in c and "version" in c for c in ans["metric_cards"])
    cit = {(c["source"], c["ref"]) for c in exp["citations"]}
    assert ("glossary", "办件质效") in cit and ("glossary", "部门绩效考核") in cit
    assert ("metric", "m_on_time_rate") in cit
    assert "办件质效" in ans["summary"] and "部门绩效考核" in ans["summary"]
    assert "不是同一" in ans["summary"] or "不能等同" in ans["summary"]

    ans33 = service.ask_question("办件质效和绩效考核是一回事吗？", "rule")
    assert ans33["summary"].startswith("不是一回事。")
    assert [t["term"] for t in ans33["explanation"]["terms"]] == ["办件质效", "部门绩效考核"]

    ans38 = service.ask_question("12345 热线工单算不算办件量？", "rule")
    assert ans38["summary"].startswith("不算。")
    term_names = {t["term"] for t in ans38["explanation"]["terms"]}
    assert {"12345 热线工单", "办件量"} <= term_names
    assert [c["id"] for c in ans38["metric_cards"]] == ["m_case_volume"]

    ans40 = service.ask_question("办结时长是怎么算的？", "rule")
    term_names40 = {t["term"] for t in ans40["explanation"]["terms"]}
    assert {"办结时长", "承诺时限"} <= term_names40
    assert "m_avg_duration" in ans40["explanation"]["cited_metric_ids"]
    assert "actual_days" in ans40["summary"]

    ans37 = service.ask_question("什么是网办率？", "rule")
    assert [t["term"] for t in ans37["explanation"]["terms"]] == ["网办率"]
    assert ans37["explanation"]["cited_metric_ids"] == ["m_online_rate", "m_offline_window_volume"]
    assert "网上大厅" in ans37["summary"] and "排除已撤销" in ans37["summary"]


def test_max_rows_truncation_and_limit_behavior(isolated_meta_db):
    _write_guardrails(max_rows=5)
    ans = service.ask_question("今年各区县的办件量是多少", "rule")
    assert ans["table"]["row_count"] == 5
    assert ans["table"]["truncated"] is True
    assert ans["validation"]["max_rows_applied"] is True
    assert ans["validation"]["row_count"] == 5
    assert ans["validation"]["ok"] is True
    assert any("max_rows=5" in w for w in ans["warnings"])

    # 单值结果不受分组截断影响
    ans2 = service.ask_question("上个月网办率是多少？", "rule")
    assert ans2["table"]["row_count"] == 1
    assert ans2["table"]["truncated"] is False
    assert ans2["validation"]["max_rows_applied"] is False
    assert ans2["validation"]["ok"] is True

    # plan.limit < max_rows：TopN 只取 limit，截断标记不归因 max_rows
    _write_guardrails(max_rows=1000)
    ans3 = service.ask_question("上个月办件量最高的5个部门是哪些？", "rule")
    assert ans3["table"]["row_count"] == 5
    assert ans3["table"]["truncated"] is True
    assert ans3["validation"]["max_rows_applied"] is False
    assert any("limit=5" in w for w in ans3["warnings"])

    # 单值 COUNT=0 时仍返回 1 行、non_empty=true（口径过滤下无匹配记录）
    ans4 = service.ask_question("上个月超期办件数是多少", "rule")
    assert ans4["answer_type"] == "answer"
    assert ans4["table"]["row_count"] == 1
    assert ans4["validation"]["non_empty"] is True and ans4["validation"]["ok"] is True


def test_history_persistence_and_filters(isolated_meta_db):
    a1 = service.ask_question("上个月各区县的办件量是多少？", "rule")
    a2 = service.ask_question("上个月办了多少件？", "rule")
    a3 = service.ask_question("什么是网办率？", "rule")
    assert isinstance(a1["id"], int) and a1["id"] > 0
    assert a1["id"] < a2["id"] < a3["id"]

    # 落库字段检查
    con = storage.get_meta_conn()
    try:
        row = con.execute("SELECT * FROM qa_history WHERE id = ?", (a1["id"],)).fetchone()
        assert row["question"] == "上个月各区县的办件量是多少？"
        assert row["mode"] == "rule"
        assert row["answer_type"] == "answer"
        assert row["intent"] == "ask_metric"
        assert row["parser"] == "rule"
        assert json.loads(row["metric_ids_json"]) == ["m_case_volume"]
        assert row["sql"] == a1["generated_sql"]
        assert row["plan_json"] and json.loads(row["plan_json"])["metric_id"] == "m_case_volume"
        assert json.loads(row["validation_json"])["ok"] is True
        answer_json = json.loads(row["answer_json"])
        assert answer_json["id"] == a1["id"]
        assert answer_json["generated_sql"] == a1["generated_sql"]
    finally:
        con.close()

    # get_answer 还原完整答案
    got = service.get_answer(a1["id"])
    assert got["id"] == a1["id"]
    assert got["feedback_status"] is None
    assert got["plan_used"]["metric_id"] == "m_case_volume"
    assert got["metric_cards"][0]["id"] == "m_case_volume"
    assert got["table"]["row_count"] == 9
    assert got["validation"]["ok"] is True
    assert service.get_answer(999999) is None

    # list_history 降序与过滤
    hist = service.list_history()
    assert hist["total"] == 3
    assert [i["id"] for i in hist["items"]] == [a3["id"], a2["id"], a1["id"]]
    item = hist["items"][0]
    assert {"id", "question", "answer_type", "intent", "parser", "metric_ids", "summary", "latency_ms", "feedback_status", "created_at"} <= set(item.keys())
    assert "网办率" in hist["items"][0]["summary"]

    clar = service.list_history(answer_type="clarification")
    assert clar["total"] == 1 and clar["items"][0]["id"] == a2["id"]
    answers = service.list_history(answer_type="answer")
    assert answers["total"] == 2
    assert service.list_history(limit=1, offset=1)["items"][0]["id"] == a2["id"]
    assert service.list_history(feedback_status="up")["total"] == 0

    # 模拟 B4 反馈更新 feedback_status 后回读
    con = storage.get_meta_conn()
    try:
        con.execute("UPDATE qa_history SET feedback_status = 'up' WHERE id = ?", (a1["id"],))
        con.commit()
    finally:
        con.close()
    assert service.get_answer(a1["id"])["feedback_status"] == "up"
    up_hist = service.list_history(feedback_status="up")
    assert up_hist["total"] == 1 and up_hist["items"][0]["id"] == a1["id"]
    with pytest.raises(ApiError):
        service.list_history(answer_type="bad")


def test_api_endpoints_and_errors(client):
    # 正常问数
    resp = client.post("/api/nlq/ask", json={"question": "上个月各区县的办件量是多少？", "mode": "rule"})
    assert resp.status_code == 200
    body = resp.json()
    assert isinstance(body["id"], int)
    assert body["answer_type"] == "answer"
    assert body["intent"] == "ask_metric"
    assert body["parser"] == "rule"
    assert body["metric_cards"][0]["id"] == "m_case_volume"
    assert body["generated_sql"].startswith("SELECT")
    assert body["validation"]["ok"] is True
    assert body["table"]["row_count"] == 9
    assert body["feedback_status"] is None
    qa_id = body["id"]

    # history
    h = client.get("/api/nlq/history")
    assert h.status_code == 200
    hb = h.json()
    assert hb["total"] == 1
    assert hb["items"][0]["id"] == qa_id
    assert hb["items"][0]["metric_ids"] == ["m_case_volume"]

    # detail
    d = client.get(f"/api/nlq/{qa_id}")
    assert d.status_code == 200
    assert d.json()["id"] == qa_id
    assert d.json()["generated_sql"] == body["generated_sql"]

    # 404 QA_NOT_FOUND
    nf = client.get("/api/nlq/999999")
    assert nf.status_code == 404
    assert nf.json()["code"] == "QA_NOT_FOUND"
    assert set(nf.json().keys()) == {"code", "message"}

    # 空问题 / 超长 / 非法 mode / 非法参数
    r = client.post("/api/nlq/ask", json={"question": "   "})
    assert r.status_code == 400
    assert r.json()["code"] == "EMPTY_QUESTION"
    r = client.post("/api/nlq/ask", json={"question": "问" * 501})
    assert r.status_code == 422
    assert r.json()["code"] == "VALIDATION_ERROR"
    r = client.post("/api/nlq/ask", json={"question": "上个月办件量", "mode": "xxx"})
    assert r.status_code == 422
    assert r.json()["code"] == "VALIDATION_ERROR"
    r = client.post("/api/nlq/ask", json={})
    assert r.status_code == 422
    assert r.json()["code"] == "VALIDATION_ERROR"
    r = client.get("/api/nlq/history?limit=0")
    assert r.status_code == 422
    r = client.get("/api/nlq/history?limit=101")
    assert r.status_code == 422
    r = client.get("/api/nlq/history?answer_type=bad")
    assert r.status_code == 422

    # mode=llm 未配置 → 400 LLM_NOT_CONFIGURED（不写库）
    r = client.post("/api/nlq/ask", json={"question": "上个月办件量是多少？", "mode": "llm"})
    assert r.status_code == 400
    assert r.json()["code"] == "LLM_NOT_CONFIGURED"
    assert client.get("/api/nlq/history").json()["total"] == 1

    # provider=none 下 mode=auto 自动规则模式
    r = client.post("/api/nlq/ask", json={"question": "什么是网办率？", "mode": "auto"})
    assert r.status_code == 200
    assert r.json()["parser"] == "rule"
    assert r.json()["intent"] == "explain_concept"


# ---------------------------------------------------------------------------
# LLM 解析路径（Mock Provider）
# ---------------------------------------------------------------------------
class FakeProvider:
    name = "openai_compatible"

    def __init__(self, plan=None, json_error=None, text=None, text_error=None):
        self.plan = plan
        self.json_error = json_error
        self.text = text
        self.text_error = text_error
        self.calls: list[tuple[str, str, str]] = []

    def is_configured(self) -> bool:
        return True

    def chat_json(self, system_prompt: str, user_prompt: str, *, temperature: float = 0.0) -> dict:
        self.calls.append(("json", system_prompt, user_prompt))
        if self.json_error is not None:
            raise self.json_error
        return self.plan

    def chat_text(self, system_prompt: str, user_prompt: str, *, temperature: float = 0.0) -> str:
        self.calls.append(("text", system_prompt, user_prompt))
        if self.text_error is not None:
            raise self.text_error
        if callable(self.text):
            return self.text(user_prompt)
        return self.text if self.text is not None else ""


def _valid_llm_plan() -> dict:
    return {
        "intent": "ask_metric",
        "metric_id": "m_case_volume",
        "dimensions": ["region"],
        "filters": [],
        "time_range": {"type": "last_month"},
        "granularity": None,
        "limit": None,
        "sort": None,
        "ambiguity": {"detected": False, "question": None, "candidates": []},
    }


def _echo_summary(user_prompt: str) -> str:
    m = re.search(r"原始摘要：(.*?)\n请只输出", user_prompt, re.S)
    return "润色后：" + (m.group(1) if m else "")


def test_llm_mode_with_mock_provider(isolated_meta_db, monkeypatch):
    fake = FakeProvider(plan=_valid_llm_plan(), text=_echo_summary)
    monkeypatch.setattr(service, "get_provider", lambda: fake)

    ans = service.ask_question("上个月各区县的办件量是多少？", "llm")
    assert ans["parser"] == "llm"
    assert ans["plan_used"]["parser"] == "llm"
    assert ans["plan_used"]["metric_id"] == "m_case_volume"
    assert ans["table"]["row_count"] == 9
    assert ans["validation"]["ok"] is True
    assert ans["metric_cards"][0]["id"] == "m_case_volume"
    assert ans["summary"].startswith("润色后：")
    # 1 次 JSON 解析 + 1 次摘要润色；系统提示包含口径目录与禁止 SQL 约束
    kinds = [c[0] for c in fake.calls]
    assert kinds == ["json", "text"]
    assert "口径目录" in fake.calls[0][1]
    assert "m_case_volume" in fake.calls[0][1]
    assert "上个月各区县的办件量是多少？" in fake.calls[0][2]

    # 数字不一致时拒绝改写并保留规则摘要
    fake_bad = FakeProvider(plan=_valid_llm_plan(), text="上个月各区县办件量合计 999 件。")
    monkeypatch.setattr(service, "get_provider", lambda: fake_bad)
    ans2 = service.ask_question("上个月各区县的办件量是多少？", "llm")
    assert ans2["summary"].startswith("上个月（2026-11-01 至 2026-11-30）")
    assert any("数字一致性" in w for w in ans2["warnings"])

    # 润色调用异常时保留规则摘要（不让整个问数失败）
    fake_text_err = FakeProvider(plan=_valid_llm_plan(), text_error=LLMCallError("polish failed"))
    monkeypatch.setattr(service, "get_provider", lambda: fake_text_err)
    ans3 = service.ask_question("上个月各区县的办件量是多少？", "llm")
    assert ans3["summary"].startswith("上个月（2026-11-01 至 2026-11-30）")
    assert ans3["validation"]["ok"] is True


def test_llm_mode_failures_return_502(isolated_meta_db, monkeypatch):
    # LLM 调用网络异常
    monkeypatch.setattr(service, "get_provider", lambda: FakeProvider(json_error=LLMCallError("boom")))
    with pytest.raises(ApiError) as e1:
        service.ask_question("上个月办件量是多少？", "llm")
    assert e1.value.code == "LLM_CALL_FAILED" and e1.value.status_code == 502

    # 模型输出包含 SQL
    bad_sql_plan = _valid_llm_plan()
    bad_sql_plan["generated_sql"] = "SELECT * FROM cases"
    monkeypatch.setattr(service, "get_provider", lambda: FakeProvider(plan=bad_sql_plan))
    with pytest.raises(ApiError) as e2:
        service.ask_question("上个月办件量是多少？", "llm")
    assert e2.value.code == "LLM_CALL_FAILED" and e2.value.status_code == 502

    # 模型输出字段内嵌 SQL
    bad_name_plan = _valid_llm_plan()
    bad_name_plan["metric_name"] = "SELECT COUNT(*) FROM cases"
    monkeypatch.setattr(service, "get_provider", lambda: FakeProvider(plan=bad_name_plan))
    with pytest.raises(ApiError) as e3:
        service.ask_question("上个月办件量是多少？", "llm")
    assert e3.value.code == "LLM_CALL_FAILED"

    # 不存在的口径
    bad_metric_plan = _valid_llm_plan()
    bad_metric_plan["metric_id"] = "m_not_exist"
    monkeypatch.setattr(service, "get_provider", lambda: FakeProvider(plan=bad_metric_plan))
    with pytest.raises(ApiError) as e4:
        service.ask_question("上个月办件量是多少？", "llm")
    assert e4.value.code == "LLM_CALL_FAILED"

    # 非法维度
    bad_dim_plan = _valid_llm_plan()
    bad_dim_plan["dimensions"] = ["not_a_dim"]
    monkeypatch.setattr(service, "get_provider", lambda: FakeProvider(plan=bad_dim_plan))
    with pytest.raises(ApiError) as e5:
        service.ask_question("上个月办件量是多少？", "llm")
    assert e5.value.code == "LLM_CALL_FAILED"


def test_auto_mode_falls_back_to_rule_and_rule_never_calls_llm(isolated_meta_db, monkeypatch):
    fake = FakeProvider(json_error=LLMCallError("network down"))
    monkeypatch.setattr(service, "get_provider", lambda: fake)
    ans = service.ask_question("上个月各区县的办件量是多少？", "auto")
    assert ans["parser"] == "rule"
    assert ans["plan_used"]["metric_id"] == "m_case_volume"
    assert ans["validation"]["ok"] is True
    assert any("已回退规则模式" in w for w in ans["warnings"])
    assert [c[0] for c in fake.calls] == ["json"]

    # 无效 LLM 计划（schema 错误）也回退规则
    fake2 = FakeProvider(plan={"intent": "ask_metric", "metric_id": "m_case_volume", "generated_sql": "SELECT 1"})
    monkeypatch.setattr(service, "get_provider", lambda: fake2)
    ans2 = service.ask_question("上个月各区县的办件量是多少？", "auto")
    assert ans2["parser"] == "rule"
    assert ans2["validation"]["ok"] is True
    assert any("已回退规则模式" in w for w in ans2["warnings"])

    # mode=rule 不调用 provider
    fake3 = FakeProvider(plan=_valid_llm_plan())
    monkeypatch.setattr(service, "get_provider", lambda: fake3)
    ans3 = service.ask_question("上个月各区县的办件量是多少？", "rule")
    assert ans3["parser"] == "rule"
    assert fake3.calls == []


def test_llm_plan_ambiguity_and_explain(isolated_meta_db, monkeypatch):
    clarify_plan = {
        "intent": "ask_metric",
        "metric_id": None,
        "dimensions": [],
        "filters": [],
        "time_range": None,
        "granularity": None,
        "limit": None,
        "sort": None,
        "ambiguity": {
            "detected": True,
            "question": "您想看办件量还是办结量？",
            "candidates": [
                {"metric_id": "m_case_volume", "name": "办件量", "reason": "multiple_metrics"},
                {"metric_id": "m_completed_volume", "name": "办结量", "reason": "multiple_metrics"},
            ],
        },
    }
    monkeypatch.setattr(service, "get_provider", lambda: FakeProvider(plan=clarify_plan))
    ans = service.ask_question("办了多少件？", "llm")
    assert ans["answer_type"] == "clarification"
    assert ans["parser"] == "llm"
    assert ans["clarification"]["question"] == "您想看办件量还是办结量？"
    assert {c["metric_id"] for c in ans["clarification"]["candidates"]} == {"m_case_volume", "m_completed_volume"}
    assert ans["generated_sql"] is None

    explain_plan = {
        "intent": "explain_concept",
        "metric_id": None,
        "dimensions": [],
        "filters": [],
        "time_range": None,
        "granularity": None,
        "limit": None,
        "sort": None,
        "ambiguity": {"detected": False, "question": None, "candidates": []},
    }
    monkeypatch.setattr(service, "get_provider", lambda: FakeProvider(plan=explain_plan))
    ans2 = service.ask_question("什么是网办率？", "llm")
    assert ans2["answer_type"] == "answer"
    assert ans2["intent"] == "explain_concept"
    assert ans2["parser"] == "llm"
    assert [t["term"] for t in ans2["explanation"]["terms"]] == ["网办率"]
    assert ans2["table"] is None and ans2["generated_sql"] is None


def test_nlq_timeout_keeps_credentials(isolated_meta_db, monkeypatch):
    def _timeout(*args, **kwargs):
        raise ApiError("SQL_TIMEOUT", "只读 SQL 执行超时（超过 15 秒，已中止）", 400)

    monkeypatch.setattr(executor, "execute_readonly_sql", _timeout)
    ans = service.ask_question("上个月各区县的办件量是多少？", "rule")
    assert ans["answer_type"] == "answer" and ans["intent"] == "ask_metric"
    assert ans["table"]["rows"] == [] and ans["table"]["row_count"] == 0
    assert ans["table"]["truncated"] is False
    assert ans["validation"]["ok"] is False
    assert ans["validation"]["non_empty"] is False
    assert ans["validation"]["filter_satisfied"] is False
    assert ans["generated_sql"] and ans["generated_sql"].startswith("SELECT")
    assert ans["metric_cards"][0]["id"] == "m_case_volume"
    assert ans["chart"]["type"] == "table"
    assert "超时" in ans["summary"]
    assert any("超时" in w for w in ans["warnings"])
    got = service.get_answer(ans["id"])
    assert got["validation"]["ok"] is False
    assert got["generated_sql"] == ans["generated_sql"]
