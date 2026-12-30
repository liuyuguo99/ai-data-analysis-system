"""系统接口：GET /api/healthz。"""
from __future__ import annotations

from fastapi import APIRouter

from .. import config, storage

router = APIRouter(tags=["system"])


@router.get("/healthz")
def healthz() -> dict:
    demo_ok = False
    meta_ok = False
    tables: list[str] = []
    demo_error: str | None = None
    try:
        con = storage.get_demo_conn(read_only=True)
        try:
            tables = [
                r[0]
                for r in con.execute(
                    "SELECT table_name FROM duckdb_tables() WHERE schema_name = 'main' ORDER BY table_name"
                ).fetchall()
            ]
            con.execute("SELECT 1").fetchone()
            demo_ok = True
        finally:
            con.close()
    except Exception as exc:  # noqa: BLE001
        demo_error = str(exc)

    try:
        con = storage.get_meta_conn()
        try:
            con.execute("SELECT 1").fetchone()
            meta_ok = True
        finally:
            con.close()
    except Exception:  # noqa: BLE001
        meta_ok = False

    return {
        "status": "ok" if (demo_ok and meta_ok) else "degraded",
        "app": config.APP_NAME,
        "version": config.APP_VERSION,
        "time": storage.now_iso(),
        "port": config.PORT,
        "checks": {
            "demo_db": {
                "ok": demo_ok,
                "path": config.rel_path(config.DEMO_DB_PATH),
                "tables": tables,
                "error": demo_error,
            },
            "meta_db": {
                "ok": meta_ok,
                "path": config.rel_path(config.META_DB_PATH),
            },
        },
    }
