"""B1 数据源测试：CSV 上传导入、表画像、元数据缓存与错误码。"""
from __future__ import annotations

import re
import shutil
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app import config, storage
from app.datasource import service as ds_service
from app.main import create_app

PROJECT_ROOT = Path(__file__).resolve().parents[2]
DATA_DIR = PROJECT_ROOT / "data"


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


SAMPLE_CSV = "id,region,amount,accept_time\n1,云河区,12.5,2026-12-01 08:00:00\n2,青禾区,-3,2026-12-02 09:30:00\n3,云河区,0,2026-12-03 10:00:00\n"


def _upload(client, filename="Demo Sales 2026.csv", content=None, **data):
    if content is None:
        content = SAMPLE_CSV.encode("utf-8")
    if isinstance(content, str):
        content = content.encode("utf-8")
    return client.post(
        "/api/datasources/upload",
        files={"file": (filename, content, "text/csv")},
        data=data,
    )


def test_clean_table_name_rules():
    assert ds_service.clean_table_name("Demo Sales 2026.csv") == "upload_demo_sales_2026"
    assert ds_service.clean_table_name("123.csv") == "upload_123"
    assert ds_service.clean_table_name("示例数据.csv") == "upload_csv"
    assert ds_service.clean_table_name("upload_sales.csv") == "upload_sales"
    assert ds_service.clean_table_name("My--File!!.csv") == "upload_my_file"
    long_name = "x" * 120 + ".csv"
    cleaned = ds_service.clean_table_name(long_name)
    assert len(cleaned) <= 64
    assert re.match(r"^[a-z_][a-z0-9_]{1,63}$", cleaned)
    # 数字开头加 upload_ 前缀
    assert ds_service.clean_table_name("2026sales.csv") == "upload_2026sales"


def test_upload_utf8_profile_and_metadata(client):
    resp = _upload(client, filename="Demo Sales 2026.csv")
    assert resp.status_code == 201
    body = resp.json()
    assert body["type"] == "csv_upload"
    assert body["name"] == "Demo Sales 2026.csv"
    assert body["table_name"] == "upload_demo_sales_2026"
    assert body["status"] == "connected"
    assert body["row_count"] == 3
    assert body["created_at"]
    assert body["columns"] == [
        {"name": "id", "type": "BIGINT"},
        {"name": "region", "type": "VARCHAR"},
        {"name": "amount", "type": "DOUBLE"},
        {"name": "accept_time", "type": "TIMESTAMP"},
    ]
    assert body["path"].endswith("Demo Sales 2026.csv")
    assert "uploads" in body["path"]
    # 文件确实落盘
    assert (config.UPLOAD_DIR / Path(body["path"]).name).exists()

    # 数据源列表
    ds_items = client.get("/api/datasources").json()["items"]
    assert len(ds_items) == 2
    uploaded_ds = [d for d in ds_items if d["type"] == "csv_upload"][0]
    assert uploaded_ds["id"] == body["id"]
    assert uploaded_ds["table_name"] == "upload_demo_sales_2026"
    assert uploaded_ds["config"]["original_filename"] == "Demo Sales 2026.csv"

    # 表列表（B0 GET 仍可用 + 上传表合并）
    tables = client.get("/api/tables").json()
    by_name = {t["table"]: t for t in tables["items"]}
    assert by_name["cases"]["row_count"] == 80002
    assert by_name["cases"]["source"] == "demo"
    assert by_name["upload_demo_sales_2026"]["row_count"] == 3
    assert by_name["upload_demo_sales_2026"]["column_count"] == 4
    assert by_name["upload_demo_sales_2026"]["source"] == "upload"
    assert "Demo Sales 2026.csv" in by_name["upload_demo_sales_2026"]["description"]
    assert "demo_meta" not in by_name

    # 画像
    prof = client.get("/api/tables/upload_demo_sales_2026/profile")
    assert prof.status_code == 200
    p = prof.json()
    assert p["table"] == "upload_demo_sales_2026"
    assert p["row_count"] == 3
    assert p["column_count"] == 4
    assert p["source"] == "upload"
    assert p["profiled_at"]
    assert p["as_of_date"] == "2026-12-30"
    assert [c["ordinal"] for c in p["columns"]] == [1, 2, 3, 4]
    id_col, region_col, amount_col, time_col = p["columns"]
    assert id_col["name"] == "id" and id_col["type"] == "BIGINT"
    assert id_col["nullable"] is True
    assert id_col["null_count"] == 0 and id_col["null_rate"] == 0.0
    assert id_col["distinct_count"] == 3
    assert id_col["min"] == 1 and id_col["max"] == 3
    assert id_col["top_values"][0]["count"] >= 1
    assert region_col["distinct_count"] == 2
    assert region_col["top_values"][0] == {"value": "云河区", "count": 2}
    assert region_col["sample_values"] == ["云河区", "青禾区"]
    assert amount_col["min"] == -3.0 and amount_col["max"] == 12.5
    assert time_col["min"] == "2026-12-01T08:00:00"
    assert time_col["max"] == "2026-12-03T10:00:00"

    # 元数据缓存写回 tables / columns
    con = storage.get_meta_conn()
    try:
        trow = con.execute(
            "SELECT t.id, t.row_count, t.column_count, t.description, t.profile_updated_at "
            "FROM tables t WHERE t.table_name = 'upload_demo_sales_2026'"
        ).fetchone()
        assert trow is not None
        assert trow["row_count"] == 3
        assert trow["column_count"] == 4
        assert trow["profile_updated_at"]
        crows = con.execute(
            "SELECT column_name, ordinal, data_type, profile_json FROM columns "
            "WHERE table_id = ? ORDER BY ordinal",
            [trow["id"]],
        ).fetchall()
        assert [r["column_name"] for r in crows] == ["id", "region", "amount", "accept_time"]
        assert [r["ordinal"] for r in crows] == [1, 2, 3, 4]
        assert crows[0]["profile_json"] is not None
        assert "distinct_count" in crows[0]["profile_json"]
    finally:
        con.close()


def test_upload_gbk_and_encoding_errors(client):
    gbk_text = "姓名,数值\n张三,1\n李四,2\n"
    # auto 识别 GBK
    r = _upload(client, filename="中文表.csv", content=gbk_text.encode("gbk"))
    assert r.status_code == 201
    body = r.json()
    assert body["table_name"] == "upload_csv"
    assert body["columns"] == [{"name": "姓名", "type": "VARCHAR"}, {"name": "数值", "type": "BIGINT"}]
    assert body["row_count"] == 2
    # 显式 gbk
    r2 = _upload(
        client,
        filename="gbk_explicit.csv",
        content=gbk_text.encode("gbk"),
        encoding="gbk",
        table_name="upload_gbk_explicit",
    )
    assert r2.status_code == 201
    assert r2.json()["name"] == "gbk_explicit.csv"
    assert r2.json()["table_name"] == "upload_gbk_explicit"

    # 声明 utf-8 但内容是 gbk -> INVALID_FILE
    r3 = _upload(client, filename="bad.csv", content=gbk_text.encode("gbk"), encoding="utf-8")
    assert r3.status_code == 400
    assert r3.json() == {
        "code": "INVALID_FILE",
        "message": "文件不是合法的 UTF-8 编码",
    }
    # 不支持的编码名
    r4 = _upload(client, filename="bad2.csv", content=b"a,b\n1,2\n", encoding="latin-1")
    assert r4.status_code == 400 and r4.json()["code"] == "INVALID_FILE"
    # 非法字节（既非 UTF-8 也非 GBK）
    r5 = _upload(client, filename="bad3.csv", content=b"\xff\xff\xff\x80\x81")
    assert r5.status_code == 400 and r5.json()["code"] == "INVALID_FILE"


def test_upload_validation_errors(client):
    # 空文件
    r = _upload(client, filename="empty.csv", content=b"")
    assert r.status_code == 400 and r.json()["code"] == "EMPTY_FILE"
    # 纯空白
    r = _upload(client, filename="blank.csv", content=b"  \n\t\n")
    assert r.status_code == 400 and r.json()["code"] == "EMPTY_FILE"
    # 非 CSV 扩展名
    r = _upload(client, filename="a.txt", content=b"a,b\n1,2\n")
    assert r.status_code == 400 and r.json()["code"] == "INVALID_FILE"
    # 表名非法
    r = _upload(client, filename="ok.csv", content=b"a,b\n1,2\n", table_name="Bad-Name!")
    assert r.status_code == 400 and r.json()["code"] == "INVALID_FILE"
    r = _upload(client, filename="ok.csv", content=b"a,b\n1,2\n", table_name="x")
    assert r.status_code == 400 and r.json()["code"] == "INVALID_FILE"
    # 列数不一致
    r = _upload(client, filename="ragged.csv", content=b"a,b\n1,2,3\n")
    assert r.status_code == 400 and r.json()["code"] == "INVALID_FILE"
    # 空表头
    r = _upload(client, filename="noheader.csv", content=b",\n1,2\n")
    assert r.status_code == 400 and r.json()["code"] == "INVALID_FILE"
    # 二进制 NUL
    r = _upload(client, filename="bin.csv", content=b"a,b\n1,\x00\n")
    assert r.status_code == 400 and r.json()["code"] in ("INVALID_FILE", "EMPTY_FILE")
    # 错误统一格式：仅 code / message 两个字段
    body = r.json()
    assert set(body.keys()) == {"code", "message"}


def test_upload_table_exists_409(client):
    r1 = _upload(client, filename="first.csv", content=b"a,b\n1,2\n", table_name="upload_dup_test")
    assert r1.status_code == 201
    r2 = _upload(client, filename="second.csv", content=b"a,b\n3,4\n", table_name="upload_dup_test")
    assert r2.status_code == 409
    assert r2.json()["code"] == "TABLE_EXISTS"
    assert set(r2.json().keys()) == {"code", "message"}
    # 显式使用演示库已有表名 -> 409
    r3 = _upload(client, filename="cases.csv", content=b"a,b\n1,2\n", table_name="cases")
    assert r3.status_code == 409 and r3.json()["code"] == "TABLE_EXISTS"
    # 409 时不残留文件
    upload_file_count = len(list(config.UPLOAD_DIR.glob("*.csv")))
    assert upload_file_count == 1


def test_upload_file_too_large_413(client, monkeypatch):
    assert ds_service.MAX_UPLOAD_BYTES == 20 * 1024 * 1024
    monkeypatch.setattr(ds_service, "MAX_UPLOAD_BYTES", 16)
    r = _upload(client, filename="big.csv", content=b"a,b\n" + b"1,2\n" * 10)
    assert r.status_code == 413
    assert r.json()["code"] == "FILE_TOO_LARGE"
    assert set(r.json().keys()) == {"code", "message"}


def test_profile_demo_table_and_cache(client):
    # dim_region
    r = client.get("/api/tables/dim_region/profile")
    assert r.status_code == 200
    p = r.json()
    assert p["table"] == "dim_region"
    assert p["row_count"] == 8
    assert p["column_count"] == 4
    assert p["source"] == "demo"
    assert p["as_of_date"] == "2026-12-30"
    cols = {c["name"]: c for c in p["columns"]}
    assert [c["ordinal"] for c in p["columns"]] == [1, 2, 3, 4]
    rc = cols["region_code"]
    assert rc["type"] == "VARCHAR"
    assert rc["null_count"] == 0 and rc["null_rate"] == 0.0
    assert rc["distinct_count"] == 8
    assert rc["min"] == "QC01" and rc["max"] == "XQ02"
    assert len(rc["top_values"]) == 5
    assert [t["count"] for t in rc["top_values"]] == sorted([t["count"] for t in rc["top_values"]], reverse=True)
    assert all(isinstance(t["value"], str) for t in rc["top_values"])
    assert 1 <= len(cols["region_name"]["sample_values"]) <= 5

    # cases（大表）：region_code 空值率 6400/80002
    r2 = client.get("/api/tables/cases/profile")
    assert r2.status_code == 200
    pc = r2.json()
    assert pc["row_count"] == 80002
    assert pc["column_count"] == 14
    assert pc["source"] == "demo"
    ccols = {c["name"]: c for c in pc["columns"]}
    reg = ccols["region_code"]
    assert reg["ordinal"] == 4
    assert reg["nullable"] is True
    assert reg["null_count"] == 6400
    assert reg["null_rate"] == 0.079998
    assert reg["distinct_count"] == 8
    assert reg["min"] == "QC01" and reg["max"] == "XQ02"
    assert len(reg["top_values"]) == 5
    assert reg["top_values"][0] == {"value": "QC01", "count": 12499}
    assert len(reg["sample_values"]) == 5
    fee = ccols["fee_amount"]
    assert fee["min"] == -500.0 and fee["max"] == 100.0
    assert ccols["finish_time"]["min"] == "2024-12-02T08:40:48"
    assert ccols["finish_time"]["max"] == "2026-12-29T17:13:28"

    # 元数据缓存：演示表首次画像创建 tables 行，重复画像不重复建行
    client.get("/api/tables/cases/profile")
    con = storage.get_meta_conn()
    try:
        rows = con.execute(
            "SELECT id, row_count, column_count, profile_updated_at FROM tables WHERE table_name = 'cases'"
        ).fetchall()
        assert len(rows) == 1
        assert rows[0]["row_count"] == 80002
        assert rows[0]["column_count"] == 14
        assert rows[0]["profile_updated_at"]
        ds_id = con.execute(
            "SELECT datasource_id FROM tables WHERE table_name = 'cases'"
        ).fetchone()[0]
        ds_type = con.execute("SELECT type FROM datasources WHERE id = ?", [ds_id]).fetchone()[0]
        assert ds_type == "duckdb_demo"
        col_count = con.execute(
            "SELECT COUNT(*) FROM columns WHERE table_id = ?", [rows[0]["id"]]
        ).fetchone()[0]
        assert col_count == 14
        col_names = [
            r[0]
            for r in con.execute(
                "SELECT column_name FROM columns WHERE table_id = ? ORDER BY ordinal",
                [rows[0]["id"]],
            ).fetchall()
        ]
        assert col_names[:4] == ["case_id", "item_code", "dept_code", "region_code"]
    finally:
        con.close()


def test_profile_not_found(client):
    for name in ("not_exist_table", "demo_meta"):
        r = client.get(f"/api/tables/{name}/profile")
        assert r.status_code == 404
        assert r.json()["code"] == "TABLE_NOT_FOUND"
        assert set(r.json().keys()) == {"code", "message"}
