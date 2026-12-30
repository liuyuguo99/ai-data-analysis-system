"""数据源接口：数据源列表、CSV 上传导入、表清单与字段画像（CONTRACT §4.1）。"""
from __future__ import annotations

import json

from fastapi import APIRouter, File, Form, UploadFile

from .. import config, storage
from ..datasource import service as ds_service
from .errors import ApiError

router = APIRouter(tags=["datasource"])

# 兼容 B0 导出名（供 system / 其他模块引用）
TABLE_DESCRIPTIONS = ds_service.TABLE_DESCRIPTIONS

JSON_MEDIA_TYPE = "application/json; charset=utf-8"


@router.get("/datasources")
def list_datasources() -> dict:
    con = storage.get_meta_conn()
    try:
        rows = con.execute(
            "SELECT id, type, name, path, table_name, status, config_json, created_at "
            "FROM datasources ORDER BY id"
        ).fetchall()
        items = []
        for r in rows:
            try:
                cfg = json.loads(r["config_json"] or "{}")
            except Exception:
                cfg = {}
            items.append({
                "id": r["id"],
                "type": r["type"],
                "name": r["name"],
                "path": r["path"],
                "table_name": r["table_name"],
                "status": r["status"],
                "config": cfg,
                "created_at": r["created_at"],
            })
        return {"items": items, "total": len(items)}
    finally:
        con.close()


@router.post("/datasources/upload", status_code=201)
async def upload_csv(
    file: UploadFile = File(...),
    table_name: str | None = Form(default=None),
    encoding: str = Form(default="auto"),
    datasource_name: str | None = Form(default=None),
) -> dict:
    data = await file.read(ds_service.MAX_UPLOAD_BYTES + 1)
    if len(data) > ds_service.MAX_UPLOAD_BYTES:
        raise ApiError(
            "FILE_TOO_LARGE",
            "上传文件超过 20MB 上限，请拆分或压缩后再上传",
            413,
        )
    return ds_service.upload_csv(
        filename=file.filename,
        content=data,
        table_name=table_name,
        encoding=encoding,
        datasource_name=datasource_name,
    )


@router.get("/tables")
def list_tables() -> dict:
    try:
        con = storage.get_demo_conn(read_only=True)
    except FileNotFoundError as exc:
        raise ApiError("DEMO_DB_NOT_FOUND", str(exc), 500) from exc
    try:
        names = [
            r[0]
            for r in con.execute(
                "SELECT table_name FROM duckdb_tables() WHERE schema_name = 'main' ORDER BY table_name"
            ).fetchall()
        ]
        # 上传表的描述来自 SQLite 元数据缓存（tables.description）
        meta_desc: dict[str, str] = {}
        try:
            mcon = storage.get_meta_conn()
            try:
                for r in mcon.execute(
                    "SELECT table_name, description FROM tables "
                    "WHERE description IS NOT NULL AND description <> '' ORDER BY id ASC"
                ).fetchall():
                    meta_desc[r["table_name"]] = r["description"]
            finally:
                mcon.close()
        except Exception:  # noqa: BLE001 - 元数据不可用时降级为空描述
            meta_desc = {}

        items = []
        for name in names:
            if name == "demo_meta":
                continue
            row_count = con.execute(f'SELECT COUNT(*) FROM "{name}"').fetchone()[0]
            column_count = con.execute(
                "SELECT COUNT(*) FROM duckdb_columns() WHERE schema_name = 'main' AND table_name = ?",
                [name],
            ).fetchone()[0]
            items.append({
                "table": name,
                "row_count": int(row_count),
                "column_count": int(column_count),
                "source": "demo" if name in config.DEMO_TABLES else "upload",
                "description": TABLE_DESCRIPTIONS.get(name) or meta_desc.get(name, ""),
            })
        return {"items": items, "total": len(items)}
    finally:
        con.close()


@router.get("/tables/{table}/profile")
def get_table_profile(table: str) -> dict:
    return ds_service.profile_table(table)
