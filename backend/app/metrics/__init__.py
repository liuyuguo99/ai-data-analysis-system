"""口径中心模块（B2）。

职责：
- 口径 CRUD（metrics）、版本快照（metric_versions，PUT 每次变更 current_version+1）
- 启用/停用、回滚（生成新版本）
- SQL 脚本导入：解析（sqlglot 确定性解析 + 可选 LLM 润色命名/定义，模型不写 SQL、不改口径）
  -> 返回 MetricDraft 草案，不落库；人工确认后 confirm 入库
- 种子口径从 data/seed_metrics.json 导入（首次启动或手动触发）

字段、版本规则、接口契约见 docs/CONTRACT.md §4.3、§5、§8。
常用入口：`from app.metrics.service import ensure_seed_metrics, get_metric, list_active_metrics`
"""
from __future__ import annotations

from .service import (
    ensure_metric_schema,
    ensure_seed_metrics,
    get_metric,
    get_metric_or_none,
    list_active_metrics,
    list_metrics,
    list_versions,
)

__all__ = [
    "ensure_metric_schema",
    "ensure_seed_metrics",
    "get_metric",
    "get_metric_or_none",
    "list_active_metrics",
    "list_metrics",
    "list_versions",
]
