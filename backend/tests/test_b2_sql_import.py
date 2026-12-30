"""B2 口径中心：SQL 导入解析（规则/可选 LLM 润色）与确认入库。"""
from __future__ import annotations

import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

import app.llm as llm_module
from app import config, storage
from app.main import create_app

PROJECT_ROOT = Path(__file__).resolve().parents[2]
DRAFT_KEYS = {
    "draft_id", "name", "aliases", "definition", "base_table", "base_joins", "dimensions",
    "filters", "time_field", "formula", "source_sql", "source_tables", "owner", "status",
    "unit", "is_additive", "precision", "confidence", "warnings", "parser", "raw_sql",
}
EXAMPLE_SQL = (
    "SELECT date_trunc('month', accept_time) AS month, COUNT(*) AS cnt "
    "FROM cases WHERE case_status <> '已撤销' GROUP BY 1"
)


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


def _seed_doc() -> dict:
    return json.loads((PROJECT_ROOT / "data" / "seed_metrics.json").read_text(encoding="utf-8"))


def assert_err(resp, status: int, code: str) -> dict:
    assert resp.status_code == status, f"期望 {status}，实际 {resp.status_code}: {resp.text}"
    body = resp.json()
    assert set(body.keys()) == {"code", "message"}, body
    assert body["code"] == code, body
    return body


def _import(client, sql: str, filename: str | None = None) -> dict:
    payload: dict = {"sql": sql}
    if filename is not None:
        payload["filename"] = filename
    resp = client.post("/api/metrics/import-sql", json=payload)
    assert resp.status_code == 200, resp.text
    return resp.json()


def _confirm_item(draft: dict, **overrides) -> dict:
    item = {
        "draft_id": draft["draft_id"],
        "name": draft["name"],
        "aliases": draft["aliases"],
        "definition": draft["definition"],
        "base_table": draft["base_table"],
        "base_joins": draft["base_joins"],
        "dimensions": draft["dimensions"],
        "filters": draft["filters"],
        "time_field": draft["time_field"],
        "formula": draft["formula"],
        "source_sql": draft["source_sql"],
        "source_tables": draft["source_tables"],
        "owner": "owner",
        "unit": "件",
        "is_additive": True,
        "precision": 0,
        "change_note": "SQL 导入确认入库",
    }
    item.update(overrides)
    return item


def _configure_llm() -> None:
    con = storage.get_meta_conn()
    try:
        settings = dict(config.DEFAULT_LLM_SETTINGS)
        settings.update({
            "provider": "openai_compatible",
            "base_url": "http://127.0.0.1:9/v1",
            "api_key": "sk-test",
            "model": "fake-model",
        })
        storage.write_setting(con, "llm_config", settings)
        con.commit()
    finally:
        con.close()


class _FakeProvider:
    name = "openai_compatible"

    def __init__(self, payload=None, exc: Exception | None = None):
        self.payload = payload
        self.exc = exc

    def is_configured(self) -> bool:
        return True

    def chat_json(self, system_prompt: str, user_prompt: str, *, temperature: float = 0.0) -> dict:
        if self.exc is not None:
            raise self.exc
        return self.payload

    def chat_text(self, system_prompt: str, user_prompt: str, *, temperature: float = 0.0) -> str:
        return ""


# ---------------------------------------------------------------------------
# 规则解析：契约示例与真实种子 SQL
# ---------------------------------------------------------------------------
def test_import_sql_contract_example(client):
    body = _import(client, EXAMPLE_SQL, "办件量.sql")
    assert set(body.keys()) == {"import_id", "parse_status", "parser", "statements_total", "drafts", "warnings"}
    assert isinstance(body["import_id"], int) and body["import_id"] > 0
    assert body["parse_status"] == "ok"
    assert body["parser"] == "rule"
    assert body["statements_total"] == 1
    assert body["warnings"] == []
    assert len(body["drafts"]) == 1
    d = body["drafts"][0]
    assert set(d.keys()) == DRAFT_KEYS
    assert d["draft_id"] == "draft_1"
    assert d["name"] == "办件量"
    assert d["aliases"] == ["办件量"]
    assert d["definition"] == "由 SQL 导入自动生成的草案，请人工确认业务含义。"
    assert d["base_table"] == "cases"
    assert d["base_joins"] == []
    assert d["dimensions"] == []
    assert d["filters"] == [
        {"field": "cases.case_status", "op": "ne", "value": "已撤销", "semantic": "来自 WHERE 条件"}
    ]
    assert d["time_field"] == "cases.accept_time"
    assert d["formula"] == "COUNT(*)"
    assert d["source_sql"] == EXAMPLE_SQL
    assert d["raw_sql"] == EXAMPLE_SQL
    assert d["source_tables"] == ["cases"]
    assert d["owner"] == "owner"
    assert d["status"] == "draft"
    assert d["unit"] is None and d["is_additive"] is None and d["precision"] is None
    assert 0 < d["confidence"] <= 1
    assert d["warnings"] == []
    assert d["parser"] == "rule"

    # 草案不落 metrics，只落 sql_imports
    assert client.get("/api/metrics").json()["total"] == 13
    con = storage.get_meta_conn()
    try:
        assert con.execute("SELECT COUNT(*) FROM metrics").fetchone()[0] == 13
        assert con.execute("SELECT COUNT(*) FROM metric_versions").fetchone()[0] == 13
        row = con.execute("SELECT * FROM sql_imports WHERE id = ?", (body["import_id"],)).fetchone()
        assert row is not None
        assert row["filename"] == "办件量.sql"
        assert row["raw_sql"] == EXAMPLE_SQL
        assert row["parse_status"] == "ok"
        assert row["parser"] == "rule"
        assert row["confirmed_metric_ids_json"] == "[]"
        assert row["confirmed_at"] is None
        draft_doc = json.loads(row["draft_json"])
        assert len(draft_doc["drafts"]) == 1
        assert draft_doc["drafts"][0]["name"] == "办件量"
    finally:
        con.close()


def test_import_sql_multi_statement_from_seed_sql(client):
    seed_by_id = {m["id"]: m for m in _seed_doc()["metrics"]}
    picks = ["m_case_volume", "m_completed_volume", "m_on_time_rate", "m_avg_satisfaction", "m_online_rate"]
    script = ";\n".join(seed_by_id[i]["source_sql"] for i in picks) + ";"
    body = _import(client, script, "源SQL导入.sql")
    assert body["parse_status"] == "ok", body["warnings"]
    assert body["parser"] == "rule"
    assert body["statements_total"] == 5
    assert body["warnings"] == []
    drafts = body["drafts"]
    assert len(drafts) == 5
    assert [d["draft_id"] for d in drafts] == [f"draft_{i}" for i in range(1, 6)]
    # 同一 filename 的多条语句自动去重命名
    names = [d["name"] for d in drafts]
    assert names[0] == "源SQL导入"
    assert len({n.casefold() for n in names}) == 5
    assert all(d["parser"] == "rule" and d["warnings"] == [] for d in drafts)
    assert all(d["confidence"] >= 0.9 for d in drafts)

    # 1. 办件量：case_volume
    d0 = drafts[0]
    assert d0["base_table"] == "cases"
    assert d0["base_joins"] == []
    assert d0["formula"] == "COUNT(*)"
    assert d0["time_field"] == "cases.accept_time"
    assert d0["filters"] == [
        {"field": "cases.case_status", "op": "ne", "value": "已撤销", "semantic": "来自 WHERE 条件"}
    ]
    assert d0["source_tables"] == ["cases"]

    # 2. 办结量
    d1 = drafts[1]
    assert d1["time_field"] == "cases.finish_time"
    assert d1["formula"] == "COUNT(*)"
    assert d1["filters"][0]["field"] == "cases.case_status"
    assert d1["filters"][0]["op"] == "eq" and d1["filters"][0]["value"] == "已办结"

    # 3. 按期办结率：CASE WHEN 占比式
    d2 = drafts[2]
    assert d2["time_field"] == "cases.finish_time"
    assert "SUM(CASE WHEN cases.is_overdue = '否'" in d2["formula"]
    assert "NULLIF(COUNT(*), 0)" in d2["formula"]
    assert d2["filters"][0]["value"] == "已办结"

    # 4. 满意度平均分：INNER JOIN → base_joins；case_evals 主表
    d3 = drafts[3]
    assert d3["base_table"] == "case_evals"
    assert d3["base_joins"] == [{"table": "cases", "on": "cases.case_id = case_evals.case_id"}]
    assert d3["time_field"] == "case_evals.eval_time"
    assert "AVG(case_evals.satisfaction_score)" in d3["formula"]
    assert d3["filters"] == []
    assert d3["source_tables"] == ["case_evals", "cases"]

    # 5. 网办率：IN 条件在公式 CASE WHEN 内，不进入 filters
    d4 = drafts[4]
    assert d4["base_table"] == "cases"
    assert d4["time_field"] == "cases.accept_time"
    assert "SUM(CASE WHEN cases.apply_channel IN" in d4["formula"]
    assert "'自助终端'" in d4["formula"]
    assert d4["filters"] == [
        {"field": "cases.case_status", "op": "ne", "value": "已撤销", "semantic": "来自 WHERE 条件"}
    ]

    assert client.get("/api/metrics").json()["total"] == 13
    con = storage.get_meta_conn()
    try:
        row = con.execute("SELECT * FROM sql_imports WHERE id = ?", (body["import_id"],)).fetchone()
        doc = json.loads(row["draft_json"])
        assert doc["statements_total"] == 5 and len(doc["drafts"]) == 5
    finally:
        con.close()


def test_import_sql_dimension_and_filter_extraction(client):
    # 已知维度列 → Dimension；时间比较不计入固定过滤
    sql1 = (
        "SELECT region_code, COUNT(*) AS cnt FROM cases "
        "WHERE case_status = '已办结' AND accept_time >= '2026-01-01' AND accept_time < '2026-02-01' "
        "GROUP BY 1"
    )
    b1 = _import(client, sql1, "各区县已办结量.sql")
    assert b1["parse_status"] == "ok", b1["warnings"]
    d1 = b1["drafts"][0]
    assert d1["dimensions"] == [{
        "code": "region",
        "name": "区县",
        "field": "dim_region.region_code",
        "label_field": "dim_region.region_name",
        "joins": [{"table": "dim_region", "on": "cases.region_code = dim_region.region_code"}],
    }]
    assert d1["filters"] == [
        {"field": "cases.case_status", "op": "eq", "value": "已办结", "semantic": "来自 WHERE 条件"}
    ]
    assert d1["time_field"] == "cases.accept_time"
    assert d1["warnings"] == []

    # IN / NE / NOT NULL / BETWEEN / GT 与渠道维度
    sql2 = (
        "SELECT apply_channel, COUNT(*) AS cnt FROM cases "
        "WHERE apply_channel IN ('网上大厅','APP') AND case_status <> '已撤销' "
        "AND is_overdue IS NOT NULL AND actual_days BETWEEN 1 AND 20 AND fee_amount > 0 "
        "AND accept_time >= '2026-01-01' GROUP BY 1"
    )
    b2 = _import(client, sql2, "渠道过滤口径.sql")
    assert b2["parse_status"] == "ok", b2["warnings"]
    d2 = b2["drafts"][0]
    assert d2["dimensions"] == [{
        "code": "channel", "name": "申请渠道", "field": "cases.apply_channel",
        "label_field": None, "joins": [],
    }]
    assert d2["filters"] == [
        {"field": "cases.apply_channel", "op": "in", "value": ["网上大厅", "APP"], "semantic": "来自 WHERE 条件"},
        {"field": "cases.case_status", "op": "ne", "value": "已撤销", "semantic": "来自 WHERE 条件"},
        {"field": "cases.is_overdue", "op": "not_null", "value": None, "semantic": "来自 WHERE 条件"},
        {"field": "cases.actual_days", "op": "between", "value": [1, 20], "semantic": "来自 WHERE 条件"},
        {"field": "cases.fee_amount", "op": "gt", "value": 0, "semantic": "来自 WHERE 条件"},
    ]
    assert d2["time_field"] == "cases.accept_time"
    assert d2["formula"] == "COUNT(*)"

    # case_evals 维度（eval_channel）
    sql3 = (
        "SELECT e.eval_channel, COUNT(*) AS cnt FROM case_evals e "
        "INNER JOIN cases c ON c.case_id = e.case_id "
        "WHERE e.eval_time >= TIMESTAMP '2026-01-01' GROUP BY 1"
    )
    b3 = _import(client, sql3, "评价渠道量.sql")
    assert b3["parse_status"] == "ok", b3["warnings"]
    d3 = b3["drafts"][0]
    assert d3["base_table"] == "case_evals"
    assert d3["base_joins"] == [{"table": "cases", "on": "cases.case_id = case_evals.case_id"}]
    assert d3["dimensions"] == [{
        "code": "eval_channel", "name": "评价渠道", "field": "case_evals.eval_channel",
        "label_field": None, "joins": [],
    }]
    assert d3["time_field"] == "case_evals.eval_time"

    # 非坐标维度列 → warning 且不瞎猜维度
    sql4 = "SELECT case_status, COUNT(*) AS cnt FROM cases WHERE accept_time >= '2026-01-01' GROUP BY 1"
    b4 = _import(client, sql4, "口径四.sql")
    assert b4["parse_status"] == "partial"
    d4 = b4["drafts"][0]
    assert d4["dimensions"] == []
    assert any("不是已知维度字段" in w for w in d4["warnings"])
    assert d4["confidence"] < 1.0


def test_import_sql_partial_warnings(client):
    # 缺聚合表达式 → formula 为空 + warning
    b1 = _import(client, "SELECT accept_time FROM cases WHERE accept_time >= '2026-01-01'", "无聚合.sql")
    assert b1["parse_status"] == "partial"
    d1 = b1["drafts"][0]
    assert d1["formula"] == ""
    assert d1["time_field"] == "cases.accept_time"
    assert any("聚合表达式" in w for w in d1["warnings"])
    assert d1["confidence"] < 0.8

    # 缺时间字段 → time_field null + warning
    b2 = _import(client, "SELECT COUNT(*) AS cnt FROM cases WHERE case_status = '已办结'", "无时间.sql")
    assert b2["parse_status"] == "partial"
    d2 = b2["drafts"][0]
    assert d2["time_field"] is None
    assert any("时间字段" in w for w in d2["warnings"])

    # OR 条件 / LIKE 无法确定性抽取 → warning，不计入 filters
    b3 = _import(
        client,
        "SELECT COUNT(*) AS cnt FROM cases WHERE accept_time >= '2026-01-01' "
        "AND (case_status = '已办结' OR case_status = '办理中')",
        "OR条件.sql",
    )
    assert b3["parse_status"] == "partial"
    d3 = b3["drafts"][0]
    assert d3["filters"] == []
    assert any("OR" in w for w in d3["warnings"])

    b4 = _import(
        client,
        "SELECT COUNT(*) AS cnt FROM cases WHERE accept_time >= '2026-01-01' AND case_id LIKE 'BJ%'",
        "LIKE条件.sql",
    )
    assert b4["parse_status"] == "partial"
    d4 = b4["drafts"][0]
    assert d4["filters"] == []
    assert any("模糊匹配" in w for w in d4["warnings"])

    # 多个聚合表达式 → 取一个 + warning
    b5 = _import(
        client,
        "SELECT date_trunc('month', accept_time) AS month, COUNT(*) AS cnt, AVG(actual_days) AS avg_days "
        "FROM cases GROUP BY 1",
        "多聚合.sql",
    )
    assert b5["parse_status"] == "partial"
    d5 = b5["drafts"][0]
    assert d5["formula"]
    assert any("聚合表达式" in w for w in d5["warnings"])


def test_import_sql_failed_and_mixed_statements(client):
    # 全部不可解析 → failed，仍返回 200
    b1 = _import(client, "SELECT FROM WHERE;", "坏SQL.sql")
    assert b1["parse_status"] == "failed"
    assert b1["drafts"] == []
    assert b1["statements_total"] == 1
    assert b1["warnings"] and any("解析失败" in w for w in b1["warnings"])
    assert b1["parser"] == "rule"
    con = storage.get_meta_conn()
    try:
        row = con.execute("SELECT parse_status, draft_json FROM sql_imports WHERE id = ?", (b1["import_id"],)).fetchone()
        assert row["parse_status"] == "failed"
        assert json.loads(row["draft_json"])["drafts"] == []
    finally:
        con.close()

    # 混合：1 条可解析 + 2 条跳过 → partial
    mixed = (
        "SELECT COUNT(*) AS cnt FROM cases WHERE accept_time >= '2026-01-01';"
        "INSERT INTO cases VALUES ('x');"
        "WITH t AS (SELECT 1 AS a) SELECT a FROM t;"
    )
    b2 = _import(client, mixed, "混合脚本.sql")
    assert b2["parse_status"] == "partial"
    assert b2["statements_total"] == 3
    assert len(b2["drafts"]) == 1
    assert len(b2["warnings"]) == 2
    assert any("第 2 条语句不是 SELECT" in w for w in b2["warnings"])
    assert any("第 3 条语句包含 WITH/CTE" in w for w in b2["warnings"])
    assert b2["drafts"][0]["formula"] == "COUNT(*)"
    assert b2["drafts"][0]["source_sql"] == "SELECT COUNT(*) AS cnt FROM cases WHERE accept_time >= '2026-01-01'"

    # 子查询语句被跳过
    b3 = _import(client, "SELECT COUNT(*) AS cnt FROM (SELECT * FROM cases) t", "子查询.sql")
    assert b3["parse_status"] == "failed"
    assert b3["drafts"] == []
    assert any("子查询" in w for w in b3["warnings"])

    # 空 SQL → 400 EMPTY_SQL
    for payload in ({"sql": ""}, {"sql": "   "}, {"sql": ";;;"}, {}, {"sql": 123}):
        resp = client.post("/api/metrics/import-sql", json=payload)
        assert_err(resp, 400, "EMPTY_SQL")
    assert_err(client.post("/api/metrics/import-sql", json={"sql": None}), 400, "EMPTY_SQL")
    # 导入失败/部分失败都不落 metrics
    assert client.get("/api/metrics").json()["total"] == 13


# ---------------------------------------------------------------------------
# 可选 LLM 润色（provider=none 不调用；成功只改名称/别名/定义；失败回退规则）
# ---------------------------------------------------------------------------
def test_import_sql_provider_none_never_calls_llm(client, monkeypatch):
    def forbidden(*args, **kwargs):
        raise AssertionError("provider=none 时不应调用 get_provider")

    monkeypatch.setattr(llm_module, "get_provider", forbidden, raising=False)
    body = _import(client, EXAMPLE_SQL, "办件量.sql")
    assert body["parser"] == "rule"
    assert body["parse_status"] == "ok"
    assert body["warnings"] == []
    assert body["drafts"][0]["parser"] == "rule"
    assert body["drafts"][0]["name"] == "办件量"


def test_import_sql_llm_polish_only_touches_name_aliases_definition(client, monkeypatch):
    _configure_llm()
    captured: dict = {}
    payload = {
        "drafts": [{
            "draft_id": "draft_1",
            "name": "润色后的办件量",
            "aliases": ["润色别名", "润色别名", " 受理量 "],
            "definition": "润色定义：按受理时间统计受理办件数，排除已撤销。",
            # 以下恶意/越权字段必须被完全忽略
            "formula": "1; DROP TABLE cases",
            "source_sql": "DROP TABLE cases",
            "filters": [],
            "time_field": "hack.time",
            "base_table": "hack",
            "status": "active",
        }]
    }

    def fake_factory(settings=None):
        captured["settings"] = settings
        return _FakeProvider(payload=payload)

    monkeypatch.setattr(llm_module, "get_provider", fake_factory, raising=False)
    body = _import(client, EXAMPLE_SQL, "办件量.sql")
    assert body["parser"] == "rule+llm"
    assert body["parse_status"] == "ok"
    assert body["warnings"] == []
    assert captured["settings"]["provider"] == "openai_compatible"
    d = body["drafts"][0]
    assert d["parser"] == "rule+llm"
    assert d["name"] == "润色后的办件量"
    assert d["aliases"] == ["润色别名", "受理量"]
    assert d["definition"] == "润色定义：按受理时间统计受理办件数，排除已撤销。"
    # 确定性字段绝不被 LLM 修改
    assert d["formula"] == "COUNT(*)"
    assert d["source_sql"] == EXAMPLE_SQL
    assert d["filters"] == [
        {"field": "cases.case_status", "op": "ne", "value": "已撤销", "semantic": "来自 WHERE 条件"}
    ]
    assert d["time_field"] == "cases.accept_time"
    assert d["base_table"] == "cases"
    assert d["status"] == "draft"
    assert d["warnings"] == []


def test_import_sql_llm_failures_fallback_to_rule(client, monkeypatch):
    _configure_llm()

    # 1) 调用异常 → 回退规则草案并 warning
    def factory_exc(settings=None):
        return _FakeProvider(exc=RuntimeError("network down"))

    monkeypatch.setattr(llm_module, "get_provider", factory_exc, raising=False)
    b1 = _import(client, EXAMPLE_SQL, "办件量.sql")
    assert b1["parser"] == "rule"
    assert b1["parse_status"] == "partial"
    d1 = b1["drafts"][0]
    assert d1["parser"] == "rule"
    assert d1["name"] == "办件量"
    assert d1["formula"] == "COUNT(*)"
    assert d1["time_field"] == "cases.accept_time"
    assert any("LLM" in w and "回退" in w for w in b1["warnings"])
    assert any("LLM" in w and "回退" in w for w in d1["warnings"])

    # 2) 返回格式错误（非 dict）→ 回退
    def factory_bad_type(settings=None):
        return _FakeProvider(payload=["not", "a", "dict"])  # type: ignore[arg-type]

    monkeypatch.setattr(llm_module, "get_provider", factory_bad_type, raising=False)
    b2 = _import(client, EXAMPLE_SQL, "办件量.sql")
    assert b2["parser"] == "rule"
    assert b2["drafts"][0]["name"] == "办件量"
    assert any("格式不合规" in w for w in b2["warnings"])

    # 3) 返回结构错误（缺少 drafts 数组）→ 回退
    def factory_bad_shape(settings=None):
        return _FakeProvider(payload={"drafts": "oops"})

    monkeypatch.setattr(llm_module, "get_provider", factory_bad_shape, raising=False)
    b3 = _import(client, EXAMPLE_SQL, "办件量.sql")
    assert b3["parser"] == "rule"
    assert b3["drafts"][0]["name"] == "办件量"
    assert any("格式不合规" in w for w in b3["warnings"])

    # 4) 返回字段不合规（name 超长、definition 为空）→ 保留规则字段并 warning
    def factory_bad_fields(settings=None):
        return _FakeProvider(payload={"drafts": [{
            "draft_id": "draft_1", "name": "x" * 101, "aliases": [], "definition": "   ",
        }]})

    monkeypatch.setattr(llm_module, "get_provider", factory_bad_fields, raising=False)
    b4 = _import(client, EXAMPLE_SQL, "办件量.sql")
    assert b4["parser"] == "rule"
    assert b4["drafts"][0]["name"] == "办件量"
    assert b4["drafts"][0]["definition"] == "由 SQL 导入自动生成的草案，请人工确认业务含义。"
    assert any("LLM" in w for w in b4["drafts"][0]["warnings"]) or any("LLM" in w for w in b4["warnings"])

    # 5) get_provider 返回 None / 工厂不存在 → 回退并 warning
    monkeypatch.setattr(llm_module, "get_provider", lambda settings=None: None, raising=False)
    b5 = _import(client, EXAMPLE_SQL, "办件量.sql")
    assert b5["parser"] == "rule"
    assert b5["drafts"][0]["name"] == "办件量"
    assert any("LLM" in w for w in b5["warnings"])

    monkeypatch.delattr(llm_module, "get_provider", raising=False)
    b6 = _import(client, EXAMPLE_SQL, "办件量.sql")
    assert b6["parser"] == "rule"
    assert b6["drafts"][0]["name"] == "办件量"
    assert any("LLM" in w for w in b6["warnings"])
    # 回退后仍不落 metrics
    assert client.get("/api/metrics").json()["total"] == 13


# ---------------------------------------------------------------------------
# import-sql/confirm 确认入库
# ---------------------------------------------------------------------------
def test_confirm_import_creates_active_metric(client):
    imp = _import(client, EXAMPLE_SQL, "办件量.sql")
    draft = imp["drafts"][0]
    item = _confirm_item(
        draft,
        name="SQL导入办件量A",
        aliases=["SQL办件量", "受理量"],
        definition="按受理时间统计受理办件数，排除已撤销。",
    )
    # 不传 status、不传 confirmed → 默认 active（人工确认即生效）
    resp = client.post("/api/metrics/import-sql/confirm", json={"import_id": imp["import_id"], "metrics": [item]})
    assert resp.status_code == 201, resp.text
    body = resp.json()
    assert set(body.keys()) == {"import_id", "created"}
    assert body["import_id"] == imp["import_id"]
    assert len(body["created"]) == 1
    m = body["created"][0]
    mid = m["id"]
    assert mid.startswith("m_") and len(mid) == 10
    assert m["name"] == "SQL导入办件量A"
    assert m["aliases"] == ["SQL办件量", "受理量"]
    assert m["definition"] == "按受理时间统计受理办件数，排除已撤销。"
    assert m["base_table"] == "cases"
    assert m["time_field"] == "cases.accept_time"
    assert m["formula"] == "COUNT(*)"
    assert m["filters"] == [
        {"field": "cases.case_status", "op": "ne", "value": "已撤销", "semantic": "来自 WHERE 条件"}
    ]
    assert m["status"] == "active"
    assert m["version"] == 1
    assert m["change_note"] == "SQL 导入确认入库"
    assert m["unit"] == "件" and m["is_additive"] is True and m["precision"] == 0
    assert m["owner"] == "owner"
    assert m["source_sql"] == EXAMPLE_SQL
    assert m["created_at"] and m["updated_at"]

    got = client.get(f"/api/metrics/{mid}")
    assert got.status_code == 200
    assert got.json()["name"] == "SQL导入办件量A"
    versions = client.get(f"/api/metrics/{mid}/versions").json()
    assert versions["total"] == 1
    v1 = versions["items"][0]
    assert v1["version"] == 1 and v1["created_by"] == "local_user"
    assert v1["snapshot"]["version"] == 1 and v1["snapshot"]["status"] == "active"
    assert v1["snapshot"]["formula"] == "COUNT(*)"
    assert client.get("/api/metrics").json()["total"] == 14

    con = storage.get_meta_conn()
    try:
        row = con.execute("SELECT * FROM sql_imports WHERE id = ?", (imp["import_id"],)).fetchone()
        assert json.loads(row["confirmed_metric_ids_json"]) == [mid]
        assert row["confirmed_at"] is not None
    finally:
        con.close()

    # 同一 import 可继续确认其他草案；confirmed_metric_ids 追加
    item2 = _confirm_item(draft, name="SQL导入办件量B", id="m_sql_b2_second", status="draft")
    resp2 = client.post("/api/metrics/import-sql/confirm", json={"import_id": imp["import_id"], "metrics": [item2]})
    assert resp2.status_code == 201, resp2.text
    assert resp2.json()["created"][0]["id"] == "m_sql_b2_second"
    assert resp2.json()["created"][0]["status"] == "draft"
    assert resp2.json()["created"][0]["version"] == 1
    con = storage.get_meta_conn()
    try:
        row = con.execute("SELECT confirmed_metric_ids_json FROM sql_imports WHERE id = ?", (imp["import_id"],)).fetchone()
        assert json.loads(row["confirmed_metric_ids_json"]) == [mid, "m_sql_b2_second"]
    finally:
        con.close()
    assert client.get("/api/metrics").json()["total"] == 15


def test_confirm_import_errors_and_atomicity(client):
    imp = _import(client, EXAMPLE_SQL, "办件量.sql")
    draft = imp["drafts"][0]
    import_id = imp["import_id"]

    # 空确认 / 导入不存在
    assert_err(client.post("/api/metrics/import-sql/confirm", json={"import_id": import_id, "metrics": []}), 400, "EMPTY_CONFIRM")
    assert_err(client.post("/api/metrics/import-sql/confirm", json={"import_id": import_id}), 400, "EMPTY_CONFIRM")
    assert_err(client.post("/api/metrics/import-sql/confirm", json={"import_id": import_id, "metrics": "x"}), 400, "EMPTY_CONFIRM")
    assert_err(client.post("/api/metrics/import-sql/confirm", json={"import_id": 99999, "metrics": [_confirm_item(draft)]}), 404, "IMPORT_NOT_FOUND")
    assert_err(client.post("/api/metrics/import-sql/confirm", json={"metrics": [_confirm_item(draft)]}), 404, "IMPORT_NOT_FOUND")
    assert_err(client.post("/api/metrics/import-sql/confirm", json={"import_id": import_id, "metrics": [123]}), 400, "INVALID_METRIC")

    def _counts():
        con = storage.get_meta_conn()
        try:
            return (
                con.execute("SELECT COUNT(*) FROM metrics").fetchone()[0],
                con.execute("SELECT COUNT(*) FROM metric_versions").fetchone()[0],
                con.execute("SELECT confirmed_metric_ids_json, confirmed_at FROM sql_imports WHERE id = ?", (import_id,)).fetchone()[:],
            )
        finally:
            con.close()

    before_metrics, before_versions, before_imp = _counts()
    assert before_metrics == 13 and before_versions == 13
    assert before_imp[0] == "[]" and before_imp[1] is None

    # 批内任一条非法公式 → 整批回滚（第一条合法也不落库）
    batch = [
        _confirm_item(draft, name="B2原子合法A", id="m_b2_atomic_a"),
        _confirm_item(draft, name="B2原子非法B", id="m_b2_atomic_b", formula="SELECT 1"),
    ]
    assert_err(client.post("/api/metrics/import-sql/confirm", json={"import_id": import_id, "metrics": batch}), 400, "INVALID_FORMULA")
    assert _counts() == (before_metrics, before_versions, before_imp)
    assert client.get("/api/metrics/m_b2_atomic_a").status_code == 404

    # 批内重名 → 409 整批回滚
    dup_name_batch = [
        _confirm_item(draft, name="B2原子重名", id="m_b2_atomic_c"),
        _confirm_item(draft, name="b2原子重名", id="m_b2_atomic_d"),
    ]
    assert_err(client.post("/api/metrics/import-sql/confirm", json={"import_id": import_id, "metrics": dup_name_batch}), 409, "METRIC_NAME_EXISTS")
    assert _counts() == (before_metrics, before_versions, before_imp)

    # 与已有种子重名 → 409
    assert_err(
        client.post("/api/metrics/import-sql/confirm", json={"import_id": import_id, "metrics": [_confirm_item(draft, name="办件量")]}),
        409, "METRIC_NAME_EXISTS",
    )
    # 与已有 ID 冲突 → 409
    assert_err(
        client.post("/api/metrics/import-sql/confirm", json={"import_id": import_id, "metrics": [_confirm_item(draft, name="B2原子ID冲突", id="m_case_volume")]}),
        409, "METRIC_ID_EXISTS",
    )
    # 状态非法 → 400
    assert_err(
        client.post("/api/metrics/import-sql/confirm", json={"import_id": import_id, "metrics": [_confirm_item(draft, name="B2原子坏状态", status="disabled")]}),
        400, "INVALID_METRIC",
    )
    # 缺少基础字段 → 400 INVALID_METRIC
    bad_item = _confirm_item(draft, name="B2缺主表")
    bad_item.pop("base_table")
    assert_err(client.post("/api/metrics/import-sql/confirm", json={"import_id": import_id, "metrics": [bad_item]}), 400, "INVALID_METRIC")
    assert _counts() == (before_metrics, before_versions, before_imp)

    # 修正后确认成功
    ok = client.post(
        "/api/metrics/import-sql/confirm",
        json={"import_id": import_id, "metrics": [_confirm_item(draft, name="B2原子合法A", id="m_b2_atomic_a")]},
    )
    assert ok.status_code == 201, ok.text
    after_metrics, after_versions, after_imp = _counts()
    assert after_metrics == 14 and after_versions == 14
    assert json.loads(after_imp[0]) == ["m_b2_atomic_a"] and after_imp[1] is not None
