"""对拍接口：数据集上传、执行对拍、历史查询与导出（CONTRACT §4.5）。"""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Body, File, Form, Query, UploadFile
from fastapi.responses import Response

from ..diff import engine, service
from .errors import ApiError

router = APIRouter(prefix="/diff", tags=["diff"])


@router.post("/datasets", status_code=201)
async def upload_dataset(
    file: UploadFile = File(...),
    name: str | None = Form(default=None),
) -> dict:
    content = await file.read(service.MAX_DATASET_BYTES + 1)
    return service.upload_dataset(filename=file.filename, content=content, name=name)


@router.post("/run")
def run_diff(payload: Any = Body(default=None)) -> dict:
    if not isinstance(payload, dict):
        raise ApiError("INVALID_DIFF_REQUEST", "对拍请求体必须是 JSON 对象（DiffRequest）", 400)
    return engine.run_diff(payload)


@router.get("")
def list_diffs(
    limit: int = Query(default=20, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
) -> dict:
    return service.list_diff_tasks(limit=limit, offset=offset)


@router.get("/{diff_id}")
def get_diff(diff_id: int) -> dict:
    return service.get_diff_task(diff_id)


@router.get("/{diff_id}/export")
def export_diff(diff_id: int, format: str = "html") -> Response:
    content, media_type, filename = service.export_diff(diff_id, format)
    return Response(
        content=content,
        media_type=media_type,
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )
