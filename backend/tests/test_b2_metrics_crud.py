"""B2 口径中心：种子导入 / CRUD / 版本 / 回滚 / 启停 / 校验错误码。"""
from __future__ import annotations

import json
import re
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app import config, storage
from app.main import create_app
from app.metrics import service

PROJECT_ROOT = Path(__file__).resolve().parents[2]
SEED_IDS = {
    "m_case_volume", "m_completed_volume", "m_on_time_rate", "m_overdue_count",
    "m_overdue_rate", "m_avg_duration", "m_avg_satisfaction", "m_good_rate",
    "m_online_rate", "m_fee_total", "m_offline_window_volume", "m_legal_person_volume",
    "m_pending_count",
}
GEN_ID_RE = re.compile(r"^m_[0-9a-f]{8}$")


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
    assert isinstance(body["message"], str) and body["message"]
    return body


def base_payload(**overrides) -> dict:
    payload = {
        "name": "B2测试口径",
        "aliases": ["临时口径"],
        "definition": "测试用口径定义：按受理时间统计，排除已撤销。",
        "base_table": "cases",
        "base_joins": [],
        "dimensions": [],
        "filters": [
            {"field": "cases.case_status", "op": "ne", "value": "已撤销", "semantic": "排除已撤销"}
        ],
        "time_field": "cases.accept_time",
        "formula": "COUNT(*)",
        "source_sql": "",
        "source_tables": ["cases"],
        "owner": "tester",
        "status": "draft",
        "unit": "件",
        "is_additive": True,
        "precision": 0,
        "change_note": "新建口径",
        "confirmed": False,
    }
    payload.update(overrides)
    return payload


# ---------------------------------------------------------------------------
# 种子导入
# ---------------------------------------------------------------------------
def test_seed_metrics_idempotent(client):
    resp = client.get("/api/metrics")
    assert resp.status_code == 200
    body = resp.json()
    assert body["total"] == 13
    assert len(body["items"]) == 13
    ids = [m["id"] for m in body["items"]]
    assert ids == sorted(ids)
    assert set(ids) == SEED_IDS

    seed_by_id = {m["id"]: m for m in _seed_doc()["metrics"]}
    for m in body["items"]:
        src = seed_by_id[m["id"]]
        assert m["status"] == "active"
        assert m["version"] == 1
        assert m["change_note"] == "种子口径"
        assert m["base_table"] == src["base_table"]
        assert m["base_joins"] == src["base_joins"]
        assert m["aliases"] == src["aliases"]
        assert m["formula"] == src["formula"]
        assert m["dimensions"] == src["dimensions"]
        assert m["filters"] == src["filters"]
        assert m["time_field"] == src["time_field"]
        assert m["unit"] == src["unit"]
        assert m["is_additive"] == src["is_additive"]
        assert m["precision"] == src["precision"]
        assert m["created_at"] and m["updated_at"]

    # 再次调用 ensure_seed_metrics 幂等：返回 0、不重复写入版本
    con = storage.get_meta_conn()
    try:
        assert service.ensure_seed_metrics(con) == 0
        assert con.execute("SELECT COUNT(*) FROM metrics").fetchone()[0] == 13
        rows = con.execute(
            "SELECT metric_id, version, created_by, change_note FROM metric_versions "
            "ORDER BY metric_id"
        ).fetchall()
        assert len(rows) == 13
        assert all(r["version"] == 1 and r["created_by"] == "seed" and r["change_note"] == "种子口径" for r in rows)
        assert {r["metric_id"] for r in rows} == SEED_IDS
    finally:
        con.close()

    resp2 = client.get("/api/metrics")
    assert resp2.status_code == 200
    assert resp2.json()["total"] == 13


def test_ensure_seed_metrics_direct_and_versions(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "META_DB_PATH", tmp_path / "direct.db")
    storage.init_meta_db()
    assert service.ensure_seed_metrics() == 13
    assert service.ensure_seed_metrics() == 0
    con = storage.get_meta_conn()
    try:
        assert con.execute("SELECT COUNT(*) FROM metrics").fetchone()[0] == 13
        assert con.execute("SELECT COUNT(*) FROM metric_versions").fetchone()[0] == 13
        row = con.execute(
            "SELECT snapshot_json FROM metric_versions WHERE metric_id = 'm_avg_satisfaction' AND version = 1"
        ).fetchone()
        snap = json.loads(row["snapshot_json"])
        expected_keys = [
            "id", "name", "aliases", "definition", "base_table", "base_joins", "dimensions",
            "filters", "time_field", "formula", "source_sql", "source_tables", "owner", "status",
            "unit", "is_additive", "precision", "version", "change_note",
        ]
        assert list(snap.keys()) == expected_keys
        assert snap["version"] == 1
        assert snap["change_note"] == "种子口径"
        assert snap["base_table"] == "case_evals"
        assert snap["base_joins"] == [{"table": "cases", "on": "case_evals.case_id = cases.case_id"}]
        assert snap["status"] == "active"
    finally:
        con.close()


# ---------------------------------------------------------------------------
# 列表筛选 / 搜索 / 分页
# ---------------------------------------------------------------------------
def test_list_filter_search_pagination(client):
    # 触发种子导入
    assert client.get("/api/metrics").json()["total"] == 13

    assert client.get("/api/metrics", params={"status": "active"}).json()["total"] == 13
    draft = client.get("/api/metrics", params={"status": "draft"}).json()
    assert draft == {"items": [], "total": 0}
    assert_err(client.get("/api/metrics", params={"status": "bogus"}), 422, "VALIDATION_ERROR")

    # q 按 name / aliases / definition 包含匹配（不区分大小写）
    seed_metrics = _seed_doc()["metrics"]
    expected = {
        m["id"] for m in seed_metrics
        if "受理量" in m["name"]
        or "受理量" in m["definition"]
        or any("受理量" in a for a in m["aliases"])
    }
    res = client.get("/api/metrics", params={"q": "受理量"})
    assert res.status_code == 200
    body = res.json()
    assert {m["id"] for m in body["items"]} == expected
    assert body["total"] == len(expected)
    assert "m_case_volume" in expected

    low = client.get("/api/metrics", params={"q": "app"}).json()
    up = client.get("/api/metrics", params={"q": "APP"}).json()
    assert low["total"] == up["total"] > 0
    assert {m["id"] for m in low["items"]} == {m["id"] for m in up["items"]}

    assert client.get("/api/metrics", params={"q": "不存在的关键词xyz"}).json() == {"items": [], "total": 0}

    # 新建 draft 后可按 status + q 组合筛选
    created = client.post("/api/metrics", json=base_payload(name="草稿筛选专用口径", aliases=["筛选词ABC"]))
    assert created.status_code == 201
    mid = created.json()["id"]
    only_draft = client.get("/api/metrics", params={"status": "draft", "q": "草稿筛选"}).json()
    assert only_draft["total"] == 1 and only_draft["items"][0]["id"] == mid
    assert client.get("/api/metrics", params={"status": "active", "q": "草稿筛选"}).json()["total"] == 0

    # 分页：按 id 升序，limit 最大 200
    all_items = client.get("/api/metrics").json()["items"]
    all_ids = [m["id"] for m in all_items]
    assert all_ids == sorted(all_ids)
    page = client.get("/api/metrics", params={"limit": 5, "offset": 10}).json()
    assert page["total"] == 14
    assert [m["id"] for m in page["items"]] == all_ids[10:15]
    capped = client.get("/api/metrics", params={"limit": 500, "offset": 0}).json()
    assert capped["total"] == 14 and len(capped["items"]) == 14


# ---------------------------------------------------------------------------
# 查询单个 / 新建 / 详情
# ---------------------------------------------------------------------------
def test_get_metric_and_not_found(client):
    res = client.get("/api/metrics/m_case_volume")
    assert res.status_code == 200
    body = res.json()
    assert body["id"] == "m_case_volume"
    assert body["name"] == "办件量"
    assert body["base_table"] == "cases"
    assert body["version"] == 1
    assert body["status"] == "active"
    assert "受理量" in body["aliases"]
    assert body["filters"][0]["field"] == "cases.case_status"

    e1 = assert_err(client.get("/api/metrics/m_not_exist"), 404, "METRIC_NOT_FOUND")
    assert "m_not_exist" in e1["message"]
    assert_err(client.get("/api/metrics/m_not_exist/versions"), 404, "METRIC_NOT_FOUND")


def test_create_draft_metric_defaults_and_snapshot(client):
    payload = {
        "name": "  B2新建草稿口径  ",
        "aliases": ["别名A", " 别名A ", "", "别名B"],
        "definition": "  新建测试定义  ",
        "base_table": "cases",
        "time_field": "cases.accept_time",
        "formula": "COUNT(*)",
    }
    res = client.post("/api/metrics", json=payload)
    assert res.status_code == 201, res.text
    m = res.json()
    mid = m["id"]
    assert GEN_ID_RE.fullmatch(mid), mid
    assert m["name"] == "B2新建草稿口径"
    assert m["aliases"] == ["别名A", "别名B"]
    assert m["definition"] == "新建测试定义"
    assert m["base_table"] == "cases"
    assert m["base_joins"] == []
    assert m["dimensions"] == []
    assert m["filters"] == []
    assert m["time_field"] == "cases.accept_time"
    assert m["formula"] == "COUNT(*)"
    assert m["source_sql"] == ""
    assert m["source_tables"] == ["cases"]
    assert m["owner"] == "owner"
    assert m["status"] == "draft"
    assert m["unit"] == ""
    assert m["is_additive"] is True
    assert m["precision"] == 0
    assert m["version"] == 1
    assert m["change_note"] == "新建口径"
    assert m["created_at"] and m["updated_at"]

    got = client.get(f"/api/metrics/{mid}")
    assert got.status_code == 200
    assert got.json() == m

    versions = client.get(f"/api/metrics/{mid}/versions").json()
    assert versions["total"] == 1
    v1 = versions["items"][0]
    assert v1["metric_id"] == mid and v1["version"] == 1
    assert v1["change_note"] == "新建口径"
    assert v1["created_by"] == "local_user"
    assert v1["created_at"]
    snap = v1["snapshot"]
    assert snap["version"] == 1
    assert snap["change_note"] == "新建口径"
    assert snap["id"] == mid and snap["name"] == "B2新建草稿口径"
    assert snap["base_table"] == "cases" and snap["base_joins"] == []
    assert snap["status"] == "draft"
    for key in ("aliases", "definition", "dimensions", "filters", "time_field", "formula",
                "source_sql", "source_tables", "owner", "unit", "is_additive", "precision"):
        assert key in snap


def test_create_with_structured_fields_and_explicit_id(client):
    payload = base_payload(
        id="m_b2_struct_ok",
        name="B2结构化口径",
        aliases=["结构口径"],
        definition="带维度与过滤条件的测试口径",
        dimensions=[
            {
                "code": "region",
                "name": "区县",
                "field": "dim_region.region_code",
                "label_field": "dim_region.region_name",
                "joins": [{"table": "dim_region", "on": "cases.region_code = dim_region.region_code"}],
            }
        ],
        filters=[
            {"field": "cases.case_status", "op": "ne", "value": "已撤销", "semantic": "排除已撤销"},
            {"field": "cases.apply_channel", "op": "in", "value": ["网上大厅", "APP"]},
            {"field": "cases.is_overdue", "op": "not_null", "value": None},
        ],
        source_sql="SELECT COUNT(*) AS value FROM cases WHERE case_status <> '已撤销'",
        source_tables=["cases", "dim_region"],
        formula="AVG(cases.actual_days)",
        unit="天",
        is_additive=False,
        precision=2,
    )
    res = client.post("/api/metrics", json=payload)
    assert res.status_code == 201, res.text
    m = res.json()
    assert m["id"] == "m_b2_struct_ok"
    assert m["version"] == 1
    assert m["dimensions"][0]["code"] == "region"
    assert m["dimensions"][0]["joins"][0]["table"] == "dim_region"
    assert m["filters"][0] == {
        "field": "cases.case_status", "op": "ne", "value": "已撤销", "semantic": "排除已撤销",
    }
    assert m["filters"][1] == {
        "field": "cases.apply_channel", "op": "in", "value": ["网上大厅", "APP"], "semantic": None,
    }
    assert m["filters"][2]["op"] == "not_null" and m["filters"][2]["value"] is None
    assert m["source_tables"] == ["cases", "dim_region"]
    assert m["is_additive"] is False and m["precision"] == 2 and m["unit"] == "天"

    # active 必须 confirmed=true
    active_payload = base_payload(name="B2待确认口径", status="active", confirmed=False)
    assert_err(client.post("/api/metrics", json=active_payload), 400, "CONFIRM_REQUIRED")
    active_payload["confirmed"] = True
    res2 = client.post("/api/metrics", json=active_payload)
    assert res2.status_code == 201
    assert res2.json()["status"] == "active"
    assert res2.json()["version"] == 1


# ---------------------------------------------------------------------------
# 校验错误码
# ---------------------------------------------------------------------------
def test_create_validation_errors(client):
    # 名称冲突（不区分大小写、忽略首尾空白）
    r1 = client.post("/api/metrics", json=base_payload(name="B2 Name Case"))
    assert r1.status_code == 201
    assert_err(client.post("/api/metrics", json=base_payload(name="  b2 name case ")), 409, "METRIC_NAME_EXISTS")
    assert_err(client.post("/api/metrics", json=base_payload(name="办件量")), 409, "METRIC_NAME_EXISTS")

    # id 冲突 / 格式非法
    assert_err(client.post("/api/metrics", json=base_payload(name="冲突ID", id="m_case_volume")), 409, "METRIC_ID_EXISTS")
    assert_err(client.post("/api/metrics", json=base_payload(name="非法ID", id="Bad-ID")), 400, "INVALID_METRIC")
    assert_err(client.post("/api/metrics", json=base_payload(name="非法ID2", id="1abc")), 400, "INVALID_METRIC")

    # formula
    for bad in ["COUNT(*) FROM cases", "SELECT 1", "(SELECT 1)", "1; DROP TABLE cases", "COUNT(*) -- x", "COUNT(*) /* x */", ""]:
        assert_err(client.post("/api/metrics", json=base_payload(name=f"坏公式{abs(hash(bad))}", formula=bad)), 400, "INVALID_FORMULA")
    no_formula = base_payload(name="缺公式")
    no_formula.pop("formula")
    assert_err(client.post("/api/metrics", json=no_formula), 422, "VALIDATION_ERROR")

    # time_field
    for bad_tf in ["accept_time", "dim_region.region_code", "cases.not_a_col", "cases.", ""]:
        assert_err(
            client.post("/api/metrics", json=base_payload(name=f"坏时间{abs(hash(bad_tf))}", time_field=bad_tf)),
            400, "INVALID_TIME_FIELD",
        )
    no_tf = base_payload(name="缺时间字段")
    no_tf.pop("time_field")
    assert_err(client.post("/api/metrics", json=no_tf), 422, "VALIDATION_ERROR")

    # base_table
    assert_err(client.post("/api/metrics", json=base_payload(name="坏主表", base_table="no_such_table")), 400, "TABLE_NOT_FOUND")
    assert_err(client.post("/api/metrics", json=base_payload(name="元数据表", base_table="demo_meta")), 400, "TABLE_NOT_FOUND")

    # dimensions
    dup_dims = [
        {"code": "region", "name": "区县", "field": "cases.region_code", "label_field": None, "joins": []},
        {"code": "region", "name": "区县2", "field": "cases.region_code", "label_field": None, "joins": []},
    ]
    assert_err(client.post("/api/metrics", json=base_payload(name="重复维度", dimensions=dup_dims)), 400, "INVALID_METRIC")
    bad_dims_cases = [
        ("坏维度编码", [{"code": "Bad-Code", "name": "x", "field": "cases.region_code", "joins": []}]),
        ("坏维度字段", [{"code": "region", "name": "x", "field": "region_code", "joins": []}]),
        ("维度字段未声明", [{"code": "region", "name": "x", "field": "dim_region.region_code", "joins": []}]),
        ("维度join表不存在", [{"code": "region", "name": "x", "field": "cases.region_code", "joins": [{"table": "no_table", "on": "a=b"}]}]),
        ("维度join非法", [{"code": "region", "name": "x", "field": "cases.region_code", "joins": [{"table": "dim_region", "on": "SELECT 1"}]}]),
    ]
    for i, (label, dims) in enumerate(bad_dims_cases):
        resp = client.post("/api/metrics", json=base_payload(name=f"坏维度{label}", dimensions=dims))
        expect_code = "TABLE_NOT_FOUND" if label == "维度join表不存在" else "INVALID_METRIC"
        assert_err(resp, 400, expect_code)

    # filters
    bad_filters = [
        {"field": "case_status", "op": "eq", "value": "x"},
        {"field": "cases.case_status", "op": "like", "value": "x"},
        {"field": "cases.apply_channel", "op": "in", "value": "网上大厅"},
        {"field": "cases.apply_channel", "op": "in", "value": []},
        {"field": "cases.actual_days", "op": "between", "value": [1]},
        {"field": "cases.is_overdue", "op": "is_null", "value": "x"},
        {"field": "cases.case_status", "op": "eq", "value": {"a": 1}},
        {"field": "no_table.col", "op": "eq", "value": 1},
    ]
    for i, flt in enumerate(bad_filters):
        assert_err(
            client.post("/api/metrics", json=base_payload(name=f"坏过滤{i}", filters=[flt])),
            400, "INVALID_METRIC",
        )

    # 标量字段
    assert_err(client.post("/api/metrics", json=base_payload(name="坏精度1", precision=7)), 400, "INVALID_METRIC")
    assert_err(client.post("/api/metrics", json=base_payload(name="坏精度2", precision=-1)), 400, "INVALID_METRIC")
    assert_err(client.post("/api/metrics", json=base_payload(name="坏精度3", precision="2")), 400, "INVALID_METRIC")
    assert_err(client.post("/api/metrics", json=base_payload(name="坏可加", is_additive="yes")), 400, "INVALID_METRIC")
    assert_err(client.post("/api/metrics", json=base_payload(name="坏状态", status="disabled")), 400, "INVALID_METRIC")
    assert_err(client.post("/api/metrics", json=base_payload(name="坏状态2", status="bogus")), 400, "INVALID_METRIC")
    assert_err(client.post("/api/metrics", json=base_payload(name="坏词义", aliases="不是数组")), 400, "INVALID_METRIC")
    assert_err(client.post("/api/metrics", json=base_payload(name="   ")), 400, "INVALID_METRIC")
    assert_err(client.post("/api/metrics", json=base_payload(name="x" * 101)), 400, "INVALID_METRIC")
    assert_err(
        client.post("/api/metrics", json=base_payload(name="坏来源SQL", source_sql="SELECT 1; DROP TABLE cases")),
        400, "INVALID_METRIC",
    )

    # 缺必填字段 → Pydantic 422
    no_name = base_payload()
    no_name.pop("name")
    assert_err(client.post("/api/metrics", json=no_name), 422, "VALIDATION_ERROR")
    no_def = base_payload(name="缺定义")
    no_def.pop("definition")
    assert_err(client.post("/api/metrics", json=no_def), 422, "VALIDATION_ERROR")


# ---------------------------------------------------------------------------
# PUT 版本 + 快照
# ---------------------------------------------------------------------------
def test_put_increments_version_and_snapshots(client):
    created = client.post("/api/metrics", json=base_payload(name="B2版本测试口径")).json()
    mid = created["id"]
    assert created["version"] == 1
    v1_def = created["definition"]

    # 仅改 definition，不传 change_note → 默认 "更新口径"
    r2 = client.put(f"/api/metrics/{mid}", json={"definition": "第二版定义：排除已撤销与已退回。"})
    assert r2.status_code == 200, r2.text
    m2 = r2.json()
    assert m2["version"] == 2
    assert m2["change_note"] == "更新口径"
    assert m2["definition"] == "第二版定义：排除已撤销与已退回。"
    # 未传字段保持原值
    assert m2["name"] == "B2版本测试口径"
    assert m2["formula"] == "COUNT(*)"
    assert m2["aliases"] == ["临时口径"]
    assert m2["status"] == "draft"
    assert m2["created_at"] == created["created_at"]

    # 改 name + formula + change_note
    r3 = client.put(
        f"/api/metrics/{mid}",
        json={"name": "B2版本测试口径改", "formula": "SUM(CASE WHEN cases.case_status = '已办结' THEN 1 ELSE 0 END)", "change_note": "调整名称与公式"},
    )
    assert r3.status_code == 200, r3.text
    m3 = r3.json()
    assert m3["version"] == 3
    assert m3["change_note"] == "调整名称与公式"
    assert m3["name"] == "B2版本测试口径改"
    assert m3["formula"].startswith("SUM(CASE WHEN")
    assert m3["status"] == "draft"

    # PUT 不能改 status（传了忽略但仍版本+1）
    r4 = client.put(f"/api/metrics/{mid}", json={"status": "active", "owner": "new_owner", "change_note": "仅改负责人"})
    assert r4.status_code == 200
    m4 = r4.json()
    assert m4["status"] == "draft"
    assert m4["version"] == 4
    assert m4["owner"] == "new_owner"
    assert m4["change_note"] == "仅改负责人"

    versions = client.get(f"/api/metrics/{mid}/versions").json()
    assert versions["total"] == 4
    assert [v["version"] for v in versions["items"]] == [4, 3, 2, 1]
    v1, v2, v3, v4 = [next(v for v in versions["items"] if v["version"] == n) for n in (1, 2, 3, 4)]
    assert v1["snapshot"]["definition"] == v1_def
    assert v1["snapshot"]["name"] == "B2版本测试口径"
    assert v1["snapshot"]["change_note"] == "新建口径"
    assert v1["created_by"] == "local_user"
    assert v2["snapshot"]["version"] == 2 and v2["snapshot"]["change_note"] == "更新口径"
    assert v2["snapshot"]["definition"] == "第二版定义：排除已撤销与已退回。"
    assert v3["snapshot"]["version"] == 3 and v3["snapshot"]["name"] == "B2版本测试口径改"
    assert v4["snapshot"]["version"] == 4 and v4["snapshot"]["status"] == "draft"
    assert v4["snapshot"]["owner"] == "new_owner"
    # 每次 PUT 新增一行历史，不覆盖旧快照
    assert v1["change_note"] == "新建口径" and v2["change_note"] == "更新口径"

    # 校验失败的 PUT 不递增版本
    assert_err(client.put(f"/api/metrics/{mid}", json={"formula": "SELECT 1"}), 400, "INVALID_FORMULA")
    assert_err(client.put(f"/api/metrics/{mid}", json={"time_field": "cases.none"}), 400, "INVALID_TIME_FIELD")
    assert_err(client.put(f"/api/metrics/{mid}", json={"name": "办件量"}), 409, "METRIC_NAME_EXISTS")
    assert client.get(f"/api/metrics/{mid}").json()["version"] == 4
    assert client.get(f"/api/metrics/{mid}/versions").json()["total"] == 4

    # 缺失口径
    assert_err(client.put("/api/metrics/m_not_exist", json={"definition": "x"}), 404, "METRIC_NOT_FOUND")


# ---------------------------------------------------------------------------
# 回滚
# ---------------------------------------------------------------------------
def test_rollback_creates_new_version_and_keeps_history(client):
    created = client.post(
        "/api/metrics",
        json=base_payload(name="B2回滚测试口径", definition="第一版定义", change_note="新建口径"),
    ).json()
    mid = created["id"]
    m2 = client.put(
        f"/api/metrics/{mid}",
        json={"name": "B2回滚测试口径V2", "definition": "第二版定义", "formula": "AVG(cases.actual_days)", "change_note": "第二版修改"},
    ).json()
    assert m2["version"] == 2

    # 回滚到 v1（默认 change_note = 回滚至 v1）
    r3 = client.post(f"/api/metrics/{mid}/rollback", json={"version": 1})
    assert r3.status_code == 200, r3.text
    m3 = r3.json()
    assert m3["version"] == 3
    assert m3["change_note"] == "回滚至 v1"
    assert m3["name"] == "B2回滚测试口径"
    assert m3["definition"] == "第一版定义"
    assert m3["formula"] == "COUNT(*)"
    assert m3["status"] == "draft"
    assert m3["created_at"] == created["created_at"]

    # 历史保留：v1/v2 快照未变，新增 v3 快照
    versions = client.get(f"/api/metrics/{mid}/versions").json()
    assert versions["total"] == 3
    assert [v["version"] for v in versions["items"]] == [3, 2, 1]
    by_v = {v["version"]: v for v in versions["items"]}
    assert by_v[1]["snapshot"]["definition"] == "第一版定义"
    assert by_v[2]["snapshot"]["definition"] == "第二版定义"
    assert by_v[2]["snapshot"]["name"] == "B2回滚测试口径V2"
    assert by_v[3]["snapshot"]["version"] == 3
    assert by_v[3]["snapshot"]["change_note"] == "回滚至 v1"
    assert by_v[3]["snapshot"]["name"] == "B2回滚测试口径"
    assert by_v[3]["snapshot"]["definition"] == "第一版定义"

    # 回滚到 v2，自定义 change_note
    r4 = client.post(f"/api/metrics/{mid}/rollback", json={"version": 2, "change_note": "恢复到 v2 内容"})
    assert r4.status_code == 200
    m4 = r4.json()
    assert m4["version"] == 4
    assert m4["change_note"] == "恢复到 v2 内容"
    assert m4["name"] == "B2回滚测试口径V2"
    assert m4["definition"] == "第二版定义"
    assert client.get(f"/api/metrics/{mid}/versions").json()["total"] == 4

    # 目标版本不存在 / 口径不存在
    assert_err(client.post(f"/api/metrics/{mid}/rollback", json={"version": 99}), 404, "VERSION_NOT_FOUND")
    assert_err(client.post("/api/metrics/m_not_exist/rollback", json={"version": 1}), 404, "METRIC_NOT_FOUND")
    # 缺 version → 422
    assert_err(client.post(f"/api/metrics/{mid}/rollback", json={}), 422, "VALIDATION_ERROR")


def test_rollback_restores_snapshot_status_and_checks_name_conflict(client):
    created = client.post(
        "/api/metrics",
        json=base_payload(name="B2回滚状态口径", status="active", confirmed=True, change_note="新建即生效"),
    ).json()
    mid = created["id"]
    assert created["status"] == "active"
    r_dis = client.post(f"/api/metrics/{mid}/disable")
    assert r_dis.status_code == 200 and r_dis.json()["status"] == "disabled"
    assert r_dis.json()["version"] == 1
    # 版本未增：仍在 v1
    assert client.get(f"/api/metrics/{mid}/versions").json()["total"] == 1
    # 回滚到 v1：快照内容（含 status=active）作为新版本 v2 写入
    r_rb = client.post(f"/api/metrics/{mid}/rollback", json={"version": 1})
    assert r_rb.status_code == 200
    assert r_rb.json()["version"] == 2
    assert r_rb.json()["status"] == "active"

    # 名称冲突的回滚被拒绝
    a = client.post("/api/metrics", json=base_payload(name="B2回滚名称A")).json()
    client.put(f"/api/metrics/{a['id']}", json={"name": "B2回滚名称A改"})
    client.post("/api/metrics", json=base_payload(name="B2回滚名称A"))
    assert_err(client.post(f"/api/metrics/{a['id']}/rollback", json={"version": 1}), 409, "METRIC_NAME_EXISTS")
    assert client.get(f"/api/metrics/{a['id']}").json()["version"] == 2


# ---------------------------------------------------------------------------
# 启用 / 停用（不增版本、不写快照）
# ---------------------------------------------------------------------------
def test_enable_disable_idempotent_no_version_bump(client):
    created = client.post("/api/metrics", json=base_payload(name="B2启停测试口径")).json()
    mid = created["id"]
    assert created["status"] == "draft" and created["version"] == 1

    r1 = client.post(f"/api/metrics/{mid}/enable")
    assert r1.status_code == 200
    assert r1.json()["status"] == "active"
    assert r1.json()["version"] == 1
    assert r1.json()["change_note"] == "新建口径"
    # 幂等
    r2 = client.post(f"/api/metrics/{mid}/enable")
    assert r2.status_code == 200
    assert r2.json()["status"] == "active" and r2.json()["version"] == 1

    r3 = client.post(f"/api/metrics/{mid}/disable")
    assert r3.status_code == 200
    assert r3.json()["status"] == "disabled" and r3.json()["version"] == 1
    r4 = client.post(f"/api/metrics/{mid}/disable")
    assert r4.status_code == 200
    assert r4.json()["status"] == "disabled" and r4.json()["version"] == 1

    r5 = client.post(f"/api/metrics/{mid}/enable")
    assert r5.status_code == 200 and r5.json()["status"] == "active" and r5.json()["version"] == 1

    # 启停不写快照
    versions = client.get(f"/api/metrics/{mid}/versions").json()
    assert versions["total"] == 1
    assert versions["items"][0]["version"] == 1
    assert versions["items"][0]["snapshot"]["status"] == "draft"

    assert_err(client.post("/api/metrics/m_not_exist/enable"), 404, "METRIC_NOT_FOUND")
    assert_err(client.post("/api/metrics/m_not_exist/disable"), 404, "METRIC_NOT_FOUND")


# ---------------------------------------------------------------------------
# 删除
# ---------------------------------------------------------------------------
def test_delete_metric_cascades_versions(client):
    created = client.post("/api/metrics", json=base_payload(name="B2删除测试口径")).json()
    mid = created["id"]
    client.put(f"/api/metrics/{mid}", json={"definition": "第二版"})
    assert client.get(f"/api/metrics/{mid}/versions").json()["total"] == 2

    r = client.delete(f"/api/metrics/{mid}")
    assert r.status_code == 200
    assert r.json() == {"deleted": True, "id": mid}
    assert_err(client.get(f"/api/metrics/{mid}"), 404, "METRIC_NOT_FOUND")
    assert_err(client.get(f"/api/metrics/{mid}/versions"), 404, "METRIC_NOT_FOUND")
    assert_err(client.delete(f"/api/metrics/{mid}"), 404, "METRIC_NOT_FOUND")
    con = storage.get_meta_conn()
    try:
        assert con.execute("SELECT COUNT(*) FROM metric_versions WHERE metric_id = ?", (mid,)).fetchone()[0] == 0
    finally:
        con.close()
    assert client.get("/api/metrics").json()["total"] == 13
