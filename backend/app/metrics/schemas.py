"""口径中心 API 请求模型（Pydantic v2）。

说明：
- 结构性类型错误由 Pydantic/FastAPI 返回 422 VALIDATION_ERROR（统一错误处理）。
- 业务字段校验（formula/time_field/table/dimension/filter 等）在 validation.py 中抛 ApiError，
  返回契约规定的 400/404/409 错误码。
"""
from __future__ import annotations

from typing import Any

from pydantic import BaseModel, ConfigDict


class MetricCreate(BaseModel):
    model_config = ConfigDict(extra="ignore")

    id: str | None = None
    name: str
    aliases: Any = None
    definition: str
    base_table: str
    base_joins: Any = None
    dimensions: Any = None
    filters: Any = None
    time_field: str | None
    formula: str | None
    source_sql: Any = ""
    source_tables: Any = None
    owner: Any = None
    status: Any = "draft"
    unit: Any = None
    is_additive: Any = None
    precision: Any = None
    change_note: Any = None
    confirmed: Any = False


class MetricUpdate(BaseModel):
    """部分更新：未传字段保持原值；status 不可通过 PUT 修改（传了忽略）。"""

    model_config = ConfigDict(extra="ignore")

    name: Any = None
    aliases: Any = None
    definition: Any = None
    base_table: Any = None
    base_joins: Any = None
    dimensions: Any = None
    filters: Any = None
    time_field: Any = None
    formula: Any = None
    source_sql: Any = None
    source_tables: Any = None
    owner: Any = None
    unit: Any = None
    is_additive: Any = None
    precision: Any = None
    change_note: Any = None


class RollbackRequest(BaseModel):
    model_config = ConfigDict(extra="ignore")

    version: int
    change_note: str | None = None


class ImportSqlRequest(BaseModel):
    model_config = ConfigDict(extra="ignore")

    sql: Any = None
    filename: str | None = None


class ConfirmImportRequest(BaseModel):
    model_config = ConfigDict(extra="ignore")

    import_id: int | None = None
    metrics: Any = None
