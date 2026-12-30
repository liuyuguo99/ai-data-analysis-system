"""B4 对拍引擎与接口测试（CONTRACT §4.5 / §5.6 / §9）。

覆盖合成验收用例：①两侧一致→PASS；②行数差；③键差集 A/B；④同键字段差异（数值容差、NULL 相等）；
⑤按维度聚合差；⑥重复键→FAIL 且 key_check.ok=false；⑦导出 HTML/JSON；另含 qa/dataset/table/sql 来源、
200k 行上限与 SQL 护栏、diff_consistency 体检规则经真实 run_diff 的集成用例、错误码。
"""
from __future__ import annotations

import io
import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app import config, storage
from app.diff import engine, service
from app.main import create_app

PROJECT_ROOT = Path(__file__).resolve().parents[2]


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


def _inline(columns, rows, label=None):
    ref = {"type": "inline", "columns": columns, "rows": rows}
    if label:
        ref["label"] = label
    return ref


def _run(**kw):
    req = {"name": kw.pop("name", "测试对拍")}
    req.update(kw)
    return engine.run_diff(req)


# ---------------------------------------------------------------------------
# 合成验收用例 ①~⑦
# ---------------------------------------------------------------------------
def test_identical_sides_pass(isolated_env):
    res = _run(
        side_a=_inline(["k", "v"], [["a", 1], ["b", 2]], "A侧：基线"),
        side_b=_inline(["k", "v"], [["a", 1], ["b", 2]], "B侧：对照"),
        keys=["k"],
        compare_columns=["v"],
    )
    assert res["status"] == "PASS"
    assert res["id"] >= 1
    assert res["key_check"] == {
        "ok": True,
        "duplicate_keys_a": 0,
        "duplicate_keys_b": 0,
        "samples_a": [],
        "samples_b": [],
    }
    assert res["row_count"] == {"a": 2, "b": 2, "diff": 0}
    assert res["key_diff"]["only_in_a_count"] == 0
    assert res["key_diff"]["only_in_b_count"] == 0
    assert res["key_diff"]["common_count"] == 2
    assert res["field_diff"]["common_rows"] == 2
    assert res["field_diff"]["diff_rows"] == 0
    assert res["field_diff"]["diff_rate"] == 0.0
    assert res["field_diff"]["by_column"] == [
        {"column": "v", "diff_count": 0, "samples": []}
    ]
    assert res["aggregation_diff"] == []
    assert "结论 PASS" in res["summary"]
    assert res["side_a"]["label"] == "A侧：基线"
    assert res["side_b"]["label"] == "B侧：对照"
    assert res["side_a"]["column_names"] == ["k", "v"]
    assert res["side_a"]["ref"]["type"] == "inline"


def test_row_count_diff_fail(isolated_env):
    res = _run(
        side_a=_inline(["k", "v"], [["a", 1], ["b", 2], ["c", 3]]),
        side_b=_inline(["k", "v"], [["a", 1], ["b", 2]]),
        keys=["k"],
        compare_columns=["v"],
    )
    assert res["status"] == "FAIL"
    assert res["row_count"] == {"a": 3, "b": 2, "diff": 1}
    assert res["key_diff"]["only_in_a_count"] == 1
    assert res["key_diff"]["only_in_a"] == [{"k": "c"}]
    assert res["field_diff"]["diff_rows"] == 0
    assert "行数 3 vs 2（差 +1）" in res["summary"]
    assert "结论 FAIL" in res["summary"]


def test_key_diff_only_in_a_and_only_in_b(isolated_env):
    res = _run(
        side_a=_inline(["k", "v"], [["k1", 1], ["k2", 2], ["k3", 3]]),
        side_b=_inline(["k", "v"], [["k2", 2], ["k3", 3], ["k4", 4]]),
        keys=["k"],
        compare_columns=["v"],
    )
    assert res["status"] == "FAIL"
    kd = res["key_diff"]
    assert kd["only_in_a_count"] == 1
    assert kd["only_in_b_count"] == 1
    assert kd["common_count"] == 2
    assert kd["only_in_a"] == [{"k": "k1"}]
    assert kd["only_in_b"] == [{"k": "k4"}]
    assert res["field_diff"]["common_rows"] == 2
    assert res["field_diff"]["diff_rows"] == 0
    assert "键差集 A\\B 1、B\\A 1" in res["summary"]


def test_field_diff_tolerance_null_and_samples(isolated_env):
    res = _run(
        side_a=_inline(
            ["k", "v", "n", "s"],
            [["k1", 100.0, None, "abc"], ["k2", 10.0, 5, "x"], ["k3", 1.0, 2, "y"]],
        ),
        side_b=_inline(
            ["k", "v", "n", "s"],
            [["k1", 100.00005, None, "abc"], ["k2", 10.05, 5, "x"], ["k3", 1.0, 2, "z"]],
        ),
        keys=["k"],
        compare_columns=["v", "n", "s"],
        tolerance={"abs": 0.0001, "rel": 0.0},
    )
    assert res["status"] == "FAIL"
    fd = res["field_diff"]
    assert fd["common_rows"] == 3
    assert fd["diff_rows"] == 2
    assert fd["diff_rate"] == pytest.approx(2 / 3)
    assert [c["column"] for c in fd["by_column"]] == ["v", "n", "s"]
    by_col = {c["column"]: c for c in fd["by_column"]}
    assert by_col["n"]["diff_count"] == 0
    assert by_col["v"]["diff_count"] == 1
    assert by_col["s"]["diff_count"] == 1
    # 数值容差内相等（k1）+ NULL == NULL（n）；k2 数值差异
    v_sample = by_col["v"]["samples"][0]
    assert v_sample["k"] == "k2"
    assert v_sample["a"] == 10.0 and v_sample["b"] == 10.05
    assert v_sample["diff"] == pytest.approx(-0.05)
    # 非数值字段差异 diff 为 null
    s_sample = by_col["s"]["samples"][0]
    assert s_sample["k"] == "k3" and s_sample["a"] == "y" and s_sample["b"] == "z"
    assert s_sample["diff"] is None
    assert len(fd["samples"]) == 2
    assert fd["samples"][0] == {
        "key": {"k": "k2"},
        "column": "v",
        "a": 10.0,
        "b": 10.05,
        "diff": pytest.approx(-0.05),
    }

    # 相对容差：|a-b| <= rel*|b|
    res2 = _run(
        side_a=_inline(["k", "v"], [["a", 1000.0]]),
        side_b=_inline(["k", "v"], [["a", 1001.0]]),
        keys=["k"],
        compare_columns=["v"],
        tolerance={"abs": 0, "rel": 0.002},
    )
    assert res2["status"] == "PASS"
    res3 = _run(
        side_a=_inline(["k", "v"], [["a", 1000.0]]),
        side_b=_inline(["k", "v"], [["a", 1001.0]]),
        keys=["k"],
        compare_columns=["v"],
        tolerance={"abs": 0, "rel": 0.0005},
    )
    assert res3["status"] == "FAIL"

    # NULL 与 NULL 相等，NULL 与非 NULL 不等
    res4 = _run(
        side_a=_inline(["k", "v"], [["a", None]]),
        side_b=_inline(["k", "v"], [["a", None]]),
        keys=["k"],
        compare_columns=["v"],
    )
    assert res4["status"] == "PASS"
    res5 = _run(
        side_a=_inline(["k", "v"], [["a", None]]),
        side_b=_inline(["k", "v"], [["a", 0]]),
        keys=["k"],
        compare_columns=["v"],
    )
    assert res5["status"] == "FAIL"
    assert res5["field_diff"]["samples"][0]["a"] is None
    assert res5["field_diff"]["samples"][0]["diff"] is None


def test_aggregation_diff_by_dimension_and_ops(isolated_env):
    res = _run(
        side_a=_inline(
            ["id", "region", "amount"],
            [["1", "QC01", 10], ["2", "QC01", 5], ["3", "QC02", 5]],
        ),
        side_b=_inline(
            ["id", "region", "amount"],
            [["1", "QC01", 15], ["2", "QC03", 7]],
        ),
        keys=["id"],
        compare_columns=[],
        aggregations=[
            {"name": "分区域合计", "dimensions": ["region"], "measure": "amount", "agg": "sum"},
            {"name": "总计", "dimensions": [], "measure": "amount", "agg": "sum"},
            {"name": "计数", "dimensions": [], "measure": "*", "agg": "count"},
            {"name": "最大", "dimensions": [], "measure": "amount", "agg": "max"},
            {"name": "平均", "dimensions": [], "measure": "amount", "agg": "avg"},
        ],
        tolerance={"abs": 0, "rel": 0},
    )
    assert res["status"] == "FAIL"
    aggs = {a["name"]: a for a in res["aggregation_diff"]}
    assert [a["name"] for a in res["aggregation_diff"]] == ["分区域合计", "总计", "计数", "最大", "平均"]

    by_region = aggs["分区域合计"]
    assert by_region["diff_count"] == 2
    assert by_region["all_equal"] is False
    assert [r["key"] for r in by_region["rows"]] == [
        {"region": "QC01"},
        {"region": "QC02"},
        {"region": "QC03"},
    ]
    r0, r1, r2 = by_region["rows"]
    assert r0["a"] == 15 and r0["b"] == 15 and r0["equal"] is True and r0["diff"] == 0
    assert r1["a"] == 5 and r1["b"] is None and r1["equal"] is False and r1["diff"] is None
    assert r2["a"] is None and r2["b"] == 7 and r2["equal"] is False and r2["diff"] is None

    assert aggs["总计"]["rows"] == [
        {"key": {}, "a": 20, "b": 22, "diff": -2, "equal": False}
    ]
    assert aggs["计数"]["rows"][0]["a"] == 3 and aggs["计数"]["rows"][0]["b"] == 2
    assert aggs["计数"]["all_equal"] is False
    assert aggs["最大"]["rows"][0]["a"] == 10 and aggs["最大"]["rows"][0]["b"] == 15
    assert aggs["平均"]["rows"][0]["a"] == pytest.approx(20 / 3)
    assert aggs["平均"]["rows"][0]["b"] == pytest.approx(11.0)

    # 聚合一致时 PASS（含容差）
    res2 = _run(
        side_a=_inline(["id", "region", "v"], [["1", "a", 1], ["2", "a", 2], ["3", "b", 4]]),
        side_b=_inline(["id", "region", "v"], [["1", "a", 1.4], ["2", "a", 1.6], ["3", "b", 4.0]]),
        keys=["id"],
        compare_columns=[],
        aggregations=[
            {"name": "平均", "dimensions": ["region"], "measure": "v", "agg": "avg"},
            {"name": "最大", "dimensions": [], "measure": "v", "agg": "max"},
            {"name": "计数", "dimensions": [], "measure": "*", "agg": "count"},
        ],
        tolerance={"abs": 0.0001, "rel": 0},
    )
    assert res2["status"] == "PASS"
    assert all(a["all_equal"] for a in res2["aggregation_diff"])
    avg_rows = {a["name"]: a for a in res2["aggregation_diff"]}["平均"]["rows"]
    assert [r["key"] for r in avg_rows] == [{"region": "a"}, {"region": "b"}]
    assert all(r["equal"] for r in avg_rows)
    assert avg_rows[0]["a"] == pytest.approx(1.5) and avg_rows[0]["b"] == pytest.approx(1.5)
    assert avg_rows[0]["diff"] == pytest.approx(0.0)


def test_duplicate_keys_fail_and_skip_other_diffs(isolated_env):
    res = _run(
        side_a=_inline(["k", "v"], [["a", 1], ["a", 2], ["b", 3]]),
        side_b=_inline(["k", "v"], [["a", 1], ["b", 3]]),
        keys=["k"],
        compare_columns=["v"],
        aggregations=[{"name": "总计", "dimensions": [], "measure": "v", "agg": "sum"}],
    )
    assert res["status"] == "FAIL"
    kc = res["key_check"]
    assert kc["ok"] is False
    assert kc["duplicate_keys_a"] == 1
    assert kc["duplicate_keys_b"] == 0
    assert kc["samples_a"] == [{"k": "a"}]
    assert kc["samples_b"] == []
    assert res["row_count"] == {"a": 3, "b": 2, "diff": 1}
    assert res["key_diff"] == {
        "only_in_a_count": 0,
        "only_in_b_count": 0,
        "common_count": 0,
        "only_in_a": [],
        "only_in_b": [],
    }
    assert res["field_diff"] == {
        "common_rows": 0,
        "diff_rows": 0,
        "diff_rate": 0.0,
        "by_column": [],
        "samples": [],
    }
    assert res["aggregation_diff"] == []
    assert "重复键" in res["summary"] and "结论 FAIL" in res["summary"]
    assert "未进行字段与聚合对拍" in res["summary"]

    # B 侧重复键（多组重复：sum(count-1)）
    res2 = _run(
        side_a=_inline(["k", "v"], [["a", 1]]),
        side_b=_inline(["k", "v"], [["a", 1], ["a", 2], ["a", 3], ["b", 4], ["b", 5]]),
        keys=["k"],
        compare_columns=["v"],
    )
    assert res2["status"] == "FAIL"
    assert res2["key_check"]["ok"] is False
    assert res2["key_check"]["duplicate_keys_a"] == 0
    assert res2["key_check"]["duplicate_keys_b"] == 3
    assert res2["key_check"]["samples_b"] == [{"k": "a"}, {"k": "b"}]


def test_sample_limit_truncation_and_default_compare_columns(isolated_env):
    res = _run(
        side_a=_inline(["k", "v"], [[f"k{i}", i] for i in range(5)]),
        side_b=_inline(["k", "v"], [["k2", 2]]),
        keys=["k"],
        compare_columns=["v"],
        sample_limit=2,
    )
    assert res["key_diff"]["only_in_a_count"] == 4
    assert len(res["key_diff"]["only_in_a"]) == 2
    assert res["samples_truncated"] is True

    # compare_columns 缺省 = 两侧除 keys 外的共有列（A 顺序）
    res2 = _run(
        side_a=_inline(["k", "a", "b", "c"], [["x", 1, 2, 3]]),
        side_b=_inline(["k", "b", "a", "d"], [["x", 2, 1, 9]]),
        keys=["k"],
    )
    assert res2["compare_columns"] == ["a", "b"]
    assert res2["status"] == "PASS"


# ---------------------------------------------------------------------------
# 请求校验 / 错误码
# ---------------------------------------------------------------------------
def test_diff_request_validation_and_error_codes(client):
    def post(body):
        return client.post("/api/diff/run", json=body)

    base = {
        "name": "校验",
        "side_a": _inline(["k", "v"], [["a", 1]]),
        "side_b": _inline(["k", "v"], [["a", 1]]),
        "keys": ["k"],
    }
    # 缺 keys
    r = post({k: v for k, v in base.items() if k != "keys"})
    assert r.status_code == 400 and r.json()["code"] == "INVALID_DIFF_REQUEST"
    # 非对象请求体
    r = post([])
    assert r.status_code == 400 and r.json()["code"] == "INVALID_DIFF_REQUEST"
    # 非法来源类型
    r = post({**base, "side_a": {"type": "csv"}})
    assert r.status_code == 400 and r.json()["code"] == "INVALID_DIFF_REQUEST"
    # inline 行列不对齐
    r = post({**base, "side_b": _inline(["k", "v"], [["a"]])})
    assert r.status_code == 400 and r.json()["code"] == "INVALID_DIFF_REQUEST"
    # 对齐键缺失
    r = post({**base, "keys": ["no_such_key"]})
    assert r.status_code == 400 and r.json()["code"] == "KEY_COLUMN_MISSING"
    # 对比列不存在
    r = post({**base, "compare_columns": ["v", "nope"]})
    assert r.status_code == 400 and r.json()["code"] == "COLUMN_NOT_FOUND"
    # 聚合列不存在
    r = post(
        {
            **base,
            "aggregations": [
                {"name": "总计", "dimensions": ["missing_dim"], "measure": "v", "agg": "sum"}
            ],
        }
    )
    assert r.status_code == 400 and r.json()["code"] == "COLUMN_NOT_FOUND"
    # 聚合算子非法
    r = post(
        {
            **base,
            "aggregations": [{"name": "x", "dimensions": [], "measure": "v", "agg": "median"}],
        }
    )
    assert r.status_code == 400 and r.json()["code"] == "INVALID_DIFF_REQUEST"
    # measure='*' 仅支持 count
    r = post(
        {
            **base,
            "aggregations": [{"name": "x", "dimensions": [], "measure": "*", "agg": "sum"}],
        }
    )
    assert r.status_code == 400 and r.json()["code"] == "INVALID_DIFF_REQUEST"
    # sample_limit / tolerance 越界
    r = post({**base, "sample_limit": 0})
    assert r.status_code == 400 and r.json()["code"] == "INVALID_DIFF_REQUEST"
    r = post({**base, "sample_limit": 501})
    assert r.status_code == 400 and r.json()["code"] == "INVALID_DIFF_REQUEST"
    r = post({**base, "tolerance": {"abs": -1, "rel": 0}})
    assert r.status_code == 400 and r.json()["code"] == "INVALID_DIFF_REQUEST"
    # 所有错误体均为 {code, message} 两字段
    for resp in (post({**base, "keys": []}),):
        body = resp.json()
        assert set(body.keys()) == {"code", "message"}


# ---------------------------------------------------------------------------
# API：运行、历史、详情、导出
# ---------------------------------------------------------------------------
def test_diff_api_run_history_detail_and_export(client):
    req = {
        "name": "合成导出对拍",
        "side_a": _inline(["k", "v"], [["a", 10], ["b", 20]], "A侧"),
        "side_b": _inline(["k", "v"], [["a", 10], ["b", 25], ["c", 0]], "B侧"),
        "keys": ["k"],
        "compare_columns": ["v"],
        "aggregations": [
            {"name": "全局合计", "dimensions": [], "measure": "v", "agg": "sum"},
            {"name": "按k合计", "dimensions": ["k"], "measure": "v", "agg": "sum"},
        ],
        "tolerance": {"abs": 0.0001, "rel": 0.0},
        "sample_limit": 50,
    }
    r = client.post("/api/diff/run", json=req)
    assert r.status_code == 200
    res = r.json()
    diff_id = res["id"]
    assert isinstance(diff_id, int) and diff_id >= 1
    assert res["status"] == "FAIL"
    assert res["name"] == "合成导出对拍"
    assert res["keys"] == ["k"]
    assert res["compare_columns"] == ["v"]
    assert res["side_a"]["row_count"] == 2 and res["side_b"]["row_count"] == 3
    assert res["key_diff"]["only_in_a_count"] == 0
    assert res["key_diff"]["only_in_b_count"] == 1
    assert res["field_diff"]["diff_rows"] == 1
    assert len(res["aggregation_diff"]) == 2
    assert isinstance(res["duration_ms"], int)

    # 历史列表
    lst = client.get("/api/diff?limit=10&offset=0")
    assert lst.status_code == 200
    body = lst.json()
    assert body["total"] == 1
    item = body["items"][0]
    assert item["id"] == diff_id
    assert item["name"] == "合成导出对拍"
    assert item["status"] == "FAIL"
    assert item["row_count_a"] == 2 and item["row_count_b"] == 3
    assert item["only_in_a"] == 0 and item["only_in_b"] == 1
    assert item["field_diff_rows"] == 1
    assert item["duration_ms"] == res["duration_ms"]
    assert "created_at" in item

    # 详情
    detail = client.get(f"/api/diff/{diff_id}")
    assert detail.status_code == 200
    assert detail.json() == res

    # 404 / 非法 format
    assert client.get("/api/diff/999999").status_code == 404
    assert client.get("/api/diff/999999").json()["code"] == "DIFF_NOT_FOUND"
    bad = client.get(f"/api/diff/{diff_id}/export?format=xml")
    assert bad.status_code == 400
    assert bad.json()["code"] == "INVALID_FORMAT"
    assert set(bad.json().keys()) == {"code", "message"}
    assert client.get("/api/diff/999999/export?format=html").json()["code"] == "DIFF_NOT_FOUND"

    # 导出 HTML（自包含中文报告）
    html_resp = client.get(f"/api/diff/{diff_id}/export?format=html")
    assert html_resp.status_code == 200
    assert "text/html" in html_resp.headers["content-type"]
    assert (
        html_resp.headers["content-disposition"]
        == f'attachment; filename="diff_report_{diff_id}.html"'
    )
    html_text = html_resp.text
    for needle in (
        "数据对拍报告",
        "FAIL",
        "两侧来源与行数",
        "A侧",
        "B侧",
        "键唯一性检查",
        "键差集",
        "字段差异",
        "按列汇总",
        "聚合对拍",
        "全局合计",
        "按k合计",
        "结论",
    ):
        assert needle in html_text, f"HTML 缺少内容：{needle}"
    assert "<script" not in html_text

    # 导出 JSON（默认 format=html；显式 format=json）
    json_resp = client.get(f"/api/diff/{diff_id}/export?format=json")
    assert json_resp.status_code == 200
    assert "application/json" in json_resp.headers["content-type"]
    assert json_resp.headers["content-disposition"] == f'attachment; filename="diff_report_{diff_id}.json"'
    assert json_resp.json() == res

    # 重复键导出说明
    dup = client.post(
        "/api/diff/run",
        json={
            "name": "重复键导出",
            "side_a": _inline(["k", "v"], [["a", 1], ["a", 2]]),
            "side_b": _inline(["k", "v"], [["a", 1]]),
            "keys": ["k"],
            "compare_columns": ["v"],
        },
    ).json()
    dup_html = client.get(f"/api/diff/{dup['id']}/export?format=html").text
    assert "存在重复键" in dup_html
    assert "重复键" in dup_html


# ---------------------------------------------------------------------------
# 来源：sql / table / qa / dataset / 护栏 / 200k 上限
# ---------------------------------------------------------------------------
def test_diff_sql_and_table_sources_and_guardrails(client):
    # sql vs table（演示库只读）
    r = client.post(
        "/api/diff/run",
        json={
            "name": "sql vs table",
            "side_a": {
                "type": "sql",
                "sql": "SELECT region_code FROM dim_region ORDER BY 1",
                "label": "A侧：SQL",
            },
            "side_b": {"type": "table", "table": "dim_region", "label": "B侧：整表"},
            "keys": ["region_code"],
            "compare_columns": [],
        },
    )
    assert r.status_code == 200
    res = r.json()
    assert res["status"] == "PASS"
    assert res["side_a"]["row_count"] == 8
    assert res["side_b"]["row_count"] == 8
    assert res["side_b"]["column_names"] == [
        "region_code",
        "region_name",
        "city_name",
        "region_type",
    ]
    assert len(res["key_diff"]["only_in_a"]) == 0

    # SQL 侧字段差异：sql 对比 inline（构造 dim_region 两列）
    probe = client.post(
        "/api/diff/run",
        json={
            "name": "probe",
            "side_a": {"type": "sql", "sql": "SELECT region_code FROM dim_region WHERE region_code = 'QC01'"},
            "side_b": _inline(["region_code"], [["QC01"]]),
            "keys": ["region_code"],
            "compare_columns": [],
        },
    )
    assert probe.status_code == 200 and probe.json()["status"] == "PASS"

    # 只读护栏：写操作 / 多语句 / 注释
    for bad_sql in (
        "DROP TABLE cases",
        "SELECT 1; SELECT 2",
        "SELECT 1 -- comment",
        "INSERT INTO dim_region VALUES ('X','x','c','t')",
    ):
        resp = client.post(
            "/api/diff/run",
            json={
                "name": "guard",
                "side_a": {"type": "sql", "sql": bad_sql},
                "side_b": _inline(["x"], [[1]]),
                "keys": ["x"],
            },
        )
        assert resp.status_code == 400, bad_sql
        body = resp.json()
        assert body["code"] == "SQL_NOT_ALLOWED"
        assert set(body.keys()) == {"code", "message"}

    # 表不存在
    resp = client.post(
        "/api/diff/run",
        json={
            "name": "missing table",
            "side_a": {"type": "table", "table": "no_such_table"},
            "side_b": _inline(["x"], [[1]]),
            "keys": ["x"],
        },
    )
    assert resp.status_code == 400
    assert resp.json()["code"] == "TABLE_NOT_FOUND"

    # 200,000 行上限（range(200001) 超限 → SQL_NOT_ALLOWED）
    resp = client.post(
        "/api/diff/run",
        json={
            "name": "limit",
            "side_a": {"type": "sql", "sql": "SELECT i FROM range(200001) AS t(i)"},
            "side_b": _inline(["i"], [[1]]),
            "keys": ["i"],
        },
    )
    assert resp.status_code == 400
    body = resp.json()
    assert body["code"] == "SQL_NOT_ALLOWED"
    assert "200000" in body["message"]


def test_diff_qa_source(client):
    ask = client.post("/api/nlq/ask", json={"question": "上个月各区县的办件量是多少？", "mode": "rule"})
    assert ask.status_code == 200
    ans = ask.json()
    qa_id = ans["id"]
    table = ans["table"]
    col_names = [c["name"] for c in table["columns"]]
    inline_rows = [[r.get(c) for c in col_names] for r in table["rows"]]

    r = client.post(
        "/api/diff/run",
        json={
            "name": "qa vs inline",
            "side_a": {"type": "qa", "qa_id": qa_id, "label": "A侧：问数答案"},
            "side_b": _inline(col_names, inline_rows, "B侧：基线"),
            "keys": ["region", "region_name"],
            "compare_columns": ["value"],
        },
    )
    assert r.status_code == 200
    res = r.json()
    assert res["status"] == "PASS"
    assert res["side_a"]["row_count"] == table["row_count"]
    assert res["side_a"]["column_names"] == col_names
    assert res["key_diff"]["common_count"] == table["row_count"]

    # B 侧改一个值 → FAIL 且字段差异
    changed = [list(row) for row in inline_rows]
    changed[0][-1] = (changed[0][-1] or 0) + 999
    r2 = client.post(
        "/api/diff/run",
        json={
            "name": "qa vs modified",
            "side_a": {"type": "qa", "qa_id": qa_id},
            "side_b": _inline(col_names, changed),
            "keys": ["region", "region_name"],
            "compare_columns": ["value"],
        },
    )
    assert r2.status_code == 200
    res2 = r2.json()
    assert res2["status"] == "FAIL"
    assert res2["field_diff"]["diff_rows"] == 1

    # 歧义反问的问答（answer_type=clarification）→ INVALID_DIFF_REQUEST
    clar = client.post("/api/nlq/ask", json={"question": "上个月办了多少件？", "mode": "rule"}).json()
    assert clar["answer_type"] == "clarification"
    r3 = client.post(
        "/api/diff/run",
        json={
            "name": "qa clar",
            "side_a": {"type": "qa", "qa_id": clar["id"]},
            "side_b": _inline(["x"], [[1]]),
            "keys": ["x"],
        },
    )
    assert r3.status_code == 400
    assert r3.json()["code"] == "INVALID_DIFF_REQUEST"

    # 不存在的 qa
    r4 = client.post(
        "/api/diff/run",
        json={
            "name": "qa missing",
            "side_a": {"type": "qa", "qa_id": 999999},
            "side_b": _inline(["x"], [[1]]),
            "keys": ["x"],
        },
    )
    assert r4.status_code == 404
    assert r4.json()["code"] == "QA_NOT_FOUND"
    # 非法 qa_id
    r5 = client.post(
        "/api/diff/run",
        json={
            "name": "qa bad",
            "side_a": {"type": "qa", "qa_id": 0},
            "side_b": _inline(["x"], [[1]]),
            "keys": ["x"],
        },
    )
    assert r5.status_code == 400 and r5.json()["code"] == "INVALID_DIFF_REQUEST"


def test_diff_dataset_source_upload_csv_xlsx(client, isolated_env):
    csv_bytes = "region,cnt\nQC01,10\nQC02,20\n".encode("utf-8")
    r = client.post(
        "/api/diff/datasets",
        files={"file": ("baseline.csv", csv_bytes, "text/csv")},
        data={"name": "基线 CSV"},
    )
    assert r.status_code == 201
    ds = r.json()
    ds_id = ds["dataset_id"]
    assert ds_id.startswith("ds_") and len(ds_id) == 11
    assert ds["filename"] == "baseline.csv"
    assert ds["columns"] == [
        {"name": "region", "type": "string"},
        {"name": "cnt", "type": "number"},
    ]
    assert ds["row_count"] == 2
    assert (isolated_env / "uploads" / f"diff_{ds_id}_baseline.csv").exists()

    # dataset vs inline → PASS
    r2 = client.post(
        "/api/diff/run",
        json={
            "name": "dataset vs inline",
            "side_a": {"type": "dataset", "dataset_id": ds_id, "label": "A侧：上传数据集"},
            "side_b": _inline(["region", "cnt"], [["QC01", 10], ["QC02", 20]]),
            "keys": ["region"],
            "compare_columns": ["cnt"],
        },
    )
    assert r2.status_code == 200
    res = r2.json()
    assert res["status"] == "PASS"
    assert res["side_a"]["row_count"] == 2
    assert res["side_a"]["label"] == "A侧：上传数据集"

    # 不存在的 dataset → 404 DATASET_NOT_FOUND
    r3 = client.post(
        "/api/diff/run",
        json={
            "name": "dataset missing",
            "side_a": {"type": "dataset", "dataset_id": "ds_00000000"},
            "side_b": _inline(["region", "cnt"], [["QC01", 10]]),
            "keys": ["region"],
        },
    )
    assert r3.status_code == 404
    assert r3.json()["code"] == "DATASET_NOT_FOUND"

    # 上传校验：空文件 / 非法扩展名 / 坏表头
    empty = client.post("/api/diff/datasets", files={"file": ("a.csv", b"", "text/csv")})
    assert empty.status_code == 400 and empty.json()["code"] == "EMPTY_FILE"
    bad_ext = client.post("/api/diff/datasets", files={"file": ("a.txt", b"x\n1\n", "text/plain")})
    assert bad_ext.status_code == 400 and bad_ext.json()["code"] == "INVALID_FILE"
    bad_header = client.post(
        "/api/diff/datasets", files={"file": ("b.csv", b"a,a\n1,2\n", "text/csv")}
    )
    assert bad_header.status_code == 400 and bad_header.json()["code"] == "INVALID_FILE"

    # XLSX 上传
    from openpyxl import Workbook

    wb = Workbook()
    ws = wb.active
    ws.append(["region", "cnt"])
    ws.append(["QC01", 10])
    ws.append(["QC02", 20.5])
    buf = io.BytesIO()
    wb.save(buf)
    xr = client.post(
        "/api/diff/datasets",
        files={
            "file": (
                "baseline.xlsx",
                buf.getvalue(),
                "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            )
        },
    )
    assert xr.status_code == 201
    xd = xr.json()
    assert xd["columns"] == [
        {"name": "region", "type": "string"},
        {"name": "cnt", "type": "number"},
    ]
    assert xd["row_count"] == 2
    r4 = client.post(
        "/api/diff/run",
        json={
            "name": "xlsx vs inline",
            "side_a": {"type": "dataset", "dataset_id": xd["dataset_id"]},
            "side_b": _inline(["region", "cnt"], [["QC01", 10], ["QC02", 20.5]]),
            "keys": ["region"],
            "compare_columns": ["cnt"],
        },
    )
    assert r4.status_code == 200 and r4.json()["status"] == "PASS"


# ---------------------------------------------------------------------------
# 体检 diff_consistency 规则经真实 run_diff 的集成用例
# ---------------------------------------------------------------------------
def test_diff_consistency_health_rule_uses_real_engine(client):
    def create_rule(rule_id, rows_a, rows_b):
        return client.post(
            "/api/health/rules",
            json={
                "id": rule_id,
                "name": f"合成对拍规则 {rule_id}",
                "table": "cases",
                "rule_type": "diff_consistency",
                "threshold": 0,
                "severity": "high",
                "params": {
                    "side_a": {"type": "inline", "columns": ["k", "v"], "rows": rows_a},
                    "side_b": {"type": "inline", "columns": ["k", "v"], "rows": rows_b},
                    "keys": ["k"],
                    "compare_columns": ["v"],
                },
            },
        )

    r1 = create_rule("hr_diff_mismatch", [["a", 1]], [["a", 2]])
    assert r1.status_code == 201, r1.text
    r2 = create_rule("hr_diff_pass", [["a", 1], ["b", 2]], [["a", 1], ["b", 2]])
    assert r2.status_code == 201, r2.text

    run1 = client.post("/api/health/run", json={"rule_ids": ["hr_diff_mismatch"]})
    assert run1.status_code == 200
    rep1 = run1.json()
    assert rep1["issues_total"] == 1
    issue = rep1["issues"][0]
    assert issue["rule_id"] == "hr_diff_mismatch"
    assert issue["rule_type"] == "diff_consistency"
    ev = issue["evidence_json"]
    assert isinstance(ev["diff_task_id"], int)
    assert ev["status"] == "FAIL"
    assert ev["only_in_a_count"] == 0
    assert ev["only_in_b_count"] == 0
    assert ev["field_diff_rows"] == 1
    assert ev["aggregation_diff_count"] == 0
    assert ev["total_diff"] == 1
    assert "字段差异 1 行" in ev["summary"]

    # 真实对拍任务已落库，可通过 /api/diff/{id} 回看
    task = client.get(f"/api/diff/{ev['diff_task_id']}")
    assert task.status_code == 200
    assert task.json()["status"] == "FAIL"
    assert task.json()["field_diff"]["diff_rows"] == 1

    run2 = client.post("/api/health/run", json={"rule_ids": ["hr_diff_pass"]})
    assert run2.status_code == 200
    rep2 = run2.json()
    assert rep2["issues_total"] == 0
    assert rep2["rules_passed"] == 1
    assert rep2["rules_total"] == 1
