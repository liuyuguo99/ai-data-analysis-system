"""数据体检接口（CONTRACT §4.2 / §5.5 / §6）：规则 CRUD、执行、运行记录、导出与问题状态。"""
from __future__ import annotations

from typing import Any, Literal, Optional

from fastapi import APIRouter, Body, Query, Response
from pydantic import BaseModel

from ..health import service as health_service
from ..health.engine import RULE_TYPES
from .errors import ApiError

router = APIRouter(prefix="/health", tags=["health"])


class HealthRuleCreateBody(BaseModel):
    id: Optional[str] = None
    name: str
    table: str
    column: Any = None
    rule_type: str
    threshold: Any = None
    params: Any = None
    severity: Optional[str] = None
    enabled: Optional[bool] = None
    description: Optional[str] = None


class HealthRuleUpdateBody(BaseModel):
    name: Optional[str] = None
    column: Any = None
    threshold: Any = None
    params: Any = None
    severity: Optional[str] = None
    enabled: Optional[bool] = None
    description: Optional[str] = None


class HealthRunBody(BaseModel):
    rule_ids: Optional[list[str]] = None
    tables: Optional[list[str]] = None


class IssueUpdateBody(BaseModel):
    status: Literal["open", "ignored", "resolved"]


@router.get("/rules")
def list_rules(
    table: str | None = Query(default=None),
    rule_type: str | None = Query(default=None),
    enabled: bool | None = Query(default=None),
) -> dict:
    if rule_type is not None and rule_type not in RULE_TYPES:
        raise ApiError(
            "VALIDATION_ERROR",
            f"rule_type 非法：{rule_type}（可选：{', '.join(RULE_TYPES)}）",
            422,
        )
    return health_service.list_rules(table=table, rule_type=rule_type, enabled=enabled)


@router.post("/rules", status_code=201)
def create_rule(body: HealthRuleCreateBody) -> dict:
    return health_service.create_rule(body.model_dump())


@router.put("/rules/{rule_id}")
def update_rule(rule_id: str, body: HealthRuleUpdateBody) -> dict:
    patch = body.model_dump(exclude_unset=True)
    return health_service.update_rule(rule_id, patch)


@router.delete("/rules/{rule_id}")
def delete_rule(rule_id: str) -> dict:
    return health_service.delete_rule(rule_id)


@router.post("/run")
def run_health_check(body: HealthRunBody | None = Body(default=None)) -> dict:
    rule_ids = body.rule_ids if body is not None else None
    tables = body.tables if body is not None else None
    return health_service.run_health_check(rule_ids=rule_ids, tables=tables)


@router.get("/runs")
def list_runs(
    limit: int = Query(default=20, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
) -> dict:
    return health_service.list_runs(limit=limit, offset=offset)


@router.get("/runs/{run_id}")
def get_run(run_id: int) -> dict:
    return health_service.get_report(run_id)


@router.get("/runs/{run_id}/export")
def export_run(run_id: int, format: str = Query(default="html")) -> Response:
    content, media_type, filename = health_service.export_report(run_id, format)
    return Response(
        content=content,
        media_type=media_type,
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


@router.put("/issues/{issue_id}")
def update_issue(issue_id: int, body: IssueUpdateBody) -> dict:
    return health_service.update_issue(issue_id, body.status)
