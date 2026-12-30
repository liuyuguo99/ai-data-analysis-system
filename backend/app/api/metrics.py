"""口径中心接口（B2 实现，契约见 docs/CONTRACT.md §4.3 / §5.1）。

每个入口先懒调用一次 ensure_seed_metrics(con)（幂等、开销极小），保证首次访问时导入 13 条种子口径。
"""
from __future__ import annotations

from fastapi import APIRouter, Query

from .. import storage
from ..metrics import schemas, service

router = APIRouter(prefix="/metrics", tags=["metrics"])


# 静态路径需先于 /{metric_id} 动态路径注册
@router.post("/import-sql")
def import_sql(payload: schemas.ImportSqlRequest) -> dict:
    with storage.meta_conn() as con:
        service.ensure_seed_metrics(con)
        return service.import_sql(payload.sql, payload.filename, con=con)


@router.post("/import-sql/confirm", status_code=201)
def confirm_import_sql(payload: schemas.ConfirmImportRequest) -> dict:
    with storage.meta_conn() as con:
        service.ensure_seed_metrics(con)
        return service.confirm_import(payload.import_id, payload.metrics, con=con)


@router.get("")
def list_metrics(
    status: str | None = Query(default=None),
    q: str | None = Query(default=None),
    limit: int = Query(default=100),
    offset: int = Query(default=0),
) -> dict:
    with storage.meta_conn() as con:
        service.ensure_seed_metrics(con)
        return service.list_metrics(con, status=status, q=q, limit=limit, offset=offset)


@router.post("", status_code=201)
def create_metric(payload: schemas.MetricCreate) -> dict:
    with storage.meta_conn() as con:
        service.ensure_seed_metrics(con)
        return service.create_metric(payload.model_dump(), con=con)


@router.get("/{metric_id}")
def get_metric(metric_id: str) -> dict:
    with storage.meta_conn() as con:
        service.ensure_seed_metrics(con)
        return service.get_metric(metric_id, con=con)


@router.put("/{metric_id}")
def update_metric(metric_id: str, payload: schemas.MetricUpdate) -> dict:
    with storage.meta_conn() as con:
        service.ensure_seed_metrics(con)
        return service.update_metric(
            metric_id, payload.model_dump(), payload.model_fields_set, con=con
        )


@router.delete("/{metric_id}")
def delete_metric(metric_id: str) -> dict:
    with storage.meta_conn() as con:
        service.ensure_seed_metrics(con)
        return service.delete_metric(metric_id, con=con)


@router.get("/{metric_id}/versions")
def list_versions(metric_id: str) -> dict:
    with storage.meta_conn() as con:
        service.ensure_seed_metrics(con)
        return service.list_versions(metric_id, con=con)


@router.post("/{metric_id}/rollback")
def rollback_metric(metric_id: str, payload: schemas.RollbackRequest) -> dict:
    with storage.meta_conn() as con:
        service.ensure_seed_metrics(con)
        return service.rollback_metric(metric_id, payload.version, payload.change_note, con=con)


@router.post("/{metric_id}/enable")
def enable_metric(metric_id: str) -> dict:
    with storage.meta_conn() as con:
        service.ensure_seed_metrics(con)
        return service.enable_metric(metric_id, con=con)


@router.post("/{metric_id}/disable")
def disable_metric(metric_id: str) -> dict:
    with storage.meta_conn() as con:
        service.ensure_seed_metrics(con)
        return service.disable_metric(metric_id, con=con)
