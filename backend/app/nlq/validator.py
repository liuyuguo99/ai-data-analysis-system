"""QueryPlan 校验与规范化（规则解析与 LLM 解析共用，CONTRACT §5.2 / §7.1）。"""
from __future__ import annotations

from datetime import date
from typing import Any

from .time_range import canonical_time_range, resolve_time_range

INTENTS = ("ask_metric", "explain_concept", "other")
GRANULARITIES = ("day", "month", "quarter", "year")
SORT_DIRECTIONS = ("asc", "desc")
OPS = (
    "eq",
    "ne",
    "in",
    "not_in",
    "gt",
    "gte",
    "lt",
    "lte",
    "between",
    "is_null",
    "not_null",
)
AMBIGUITY_REASONS = (
    "multiple_metrics",
    "time_field_ambiguous",
    "missing_time_range",
    "concept_too_broad",
    "unsupported",
)


class PlanValidationError(Exception):
    """计划 schema/语义校验失败。"""

    def __init__(self, message: str, code: str = "INVALID_PLAN", status_code: int = 400):
        super().__init__(message)
        self.message = message
        self.code = code
        self.status_code = status_code


def _is_scalar(value: Any) -> bool:
    return isinstance(value, (str, int, float)) and not isinstance(value, bool)


def _validate_filter(fcond: Any, dim_codes: set[str] | None) -> dict[str, Any]:
    if not isinstance(fcond, dict):
        raise PlanValidationError("filters 每项必须是对象 {field, op, value}")
    field = fcond.get("field")
    op = fcond.get("op")
    value = fcond.get("value")
    if not isinstance(field, str) or not field:
        raise PlanValidationError("filters[].field 必须是非空字符串")
    if dim_codes is not None and field not in dim_codes:
        raise PlanValidationError(f"筛选字段 {field} 不是该口径的维度编码")
    if op not in OPS:
        raise PlanValidationError(f"不支持的筛选操作符：{op!r}")
    if op == "is_null" or op == "not_null":
        value = None
    elif op in ("in", "not_in"):
        if not isinstance(value, list) or not value or not all(_is_scalar(v) for v in value):
            raise PlanValidationError(f"筛选 {field} 的 {op} 值必须是非空标量数组")
        value = list(value)
    elif op == "between":
        if (
            not isinstance(value, list)
            or len(value) != 2
            or not all(_is_scalar(v) for v in value)
        ):
            raise PlanValidationError(f"筛选 {field} 的 between 值必须是 [low, high] 两元素数组")
        value = list(value)
    else:
        if not _is_scalar(value):
            raise PlanValidationError(f"筛选 {field} 的 {op} 值必须是标量")
    return {"field": field, "op": op, "value": value}


def normalize_plan(
    plan: Any,
    metrics_all: dict[str, dict[str, Any]],
    *,
    today: date | None = None,
) -> dict[str, Any]:
    """严格校验并规范化 QueryPlan；metrics_all 包含全部状态口径（用于区分不存在/停用）。"""
    if not isinstance(plan, dict):
        raise PlanValidationError("QueryPlan 必须是 JSON 对象")

    intent = plan.get("intent")
    if intent not in INTENTS:
        raise PlanValidationError(f"intent 必须是 ask_metric / explain_concept / other，收到：{intent!r}")

    # ---- 歧义信息 ----
    amb_raw = plan.get("ambiguity")
    if amb_raw is None:
        amb_raw = {}
    if not isinstance(amb_raw, dict):
        raise PlanValidationError("ambiguity 必须是对象")
    detected = amb_raw.get("detected", False)
    if not isinstance(detected, bool):
        raise PlanValidationError("ambiguity.detected 必须是布尔值")
    amb_question = amb_raw.get("question")
    if amb_question is not None and not isinstance(amb_question, str):
        raise PlanValidationError("ambiguity.question 必须是字符串或 null")
    if isinstance(amb_question, str):
        amb_question = amb_question.strip() or None
    amb_candidates_raw = amb_raw.get("candidates") or []
    if not isinstance(amb_candidates_raw, list):
        raise PlanValidationError("ambiguity.candidates 必须是数组")
    amb_candidates: list[dict[str, Any]] = []
    for idx, c in enumerate(amb_candidates_raw):
        if not isinstance(c, dict):
            raise PlanValidationError(f"ambiguity.candidates[{idx}] 必须是对象")
        cid = c.get("metric_id")
        if not isinstance(cid, str) or not cid:
            raise PlanValidationError(f"ambiguity.candidates[{idx}].metric_id 必须是非空字符串")
        if cid not in metrics_all:
            raise PlanValidationError(f"候选口径不存在：{cid}", code="METRIC_NOT_FOUND")
        cname = c.get("name")
        if not isinstance(cname, str) or not cname.strip():
            cname = metrics_all[cid].get("name") or cid
        creason = c.get("reason")
        if not isinstance(creason, str) or not creason.strip():
            creason = f"候选口径：{cname}"
        amb_candidates.append({"metric_id": cid, "name": cname, "reason": creason})

    reason = amb_raw.get("reason")
    if reason not in AMBIGUITY_REASONS:
        if intent == "other":
            reason = "unsupported"
        elif amb_candidates:
            first_reason = amb_candidates[0].get("reason", "")
            reason = first_reason if first_reason in AMBIGUITY_REASONS else "multiple_metrics"
        elif detected:
            reason = "unsupported"
        else:
            reason = None

    # 其他无法理解：强制标记为 unsupported 反问
    if intent == "other" and not detected:
        detected = True
        if reason is None:
            reason = "unsupported"
        if not amb_question:
            amb_question = "抱歉，暂时无法理解该问题或演示库不包含相关数据，请补充想查询的口径（如办件量、办结量、超期率等）或换个说法。"

    # ---- 口径 identity ----
    metric_id = plan.get("metric_id")
    if metric_id is not None:
        if not isinstance(metric_id, str) or not metric_id.strip():
            raise PlanValidationError("metric_id 必须是字符串或 null")
        metric_id = metric_id.strip()
    metric_name = None
    metric: dict[str, Any] | None = None
    if metric_id is not None:
        metric = metrics_all.get(metric_id)
        if metric is None:
            raise PlanValidationError(f"口径不存在：{metric_id}", code="METRIC_NOT_FOUND")
        if metric.get("status") != "active" and not (detected or intent != "ask_metric"):
            raise PlanValidationError(
                f"口径未启用（status={metric.get('status')}）：{metric_id}",
                code="METRIC_DISABLED",
            )
        if metric.get("status") != "active" and detected:
            # 反问候选只允许 active 口径；显式引用非 active 计划非法
            raise PlanValidationError(
                f"口径未启用（status={metric.get('status')}）：{metric_id}",
                code="METRIC_DISABLED",
            )
        metric_name = metric.get("name") or metric_id
    elif intent == "ask_metric" and not detected:
        raise PlanValidationError("ask_metric 计划必须给出 metric_id")

    # ---- dimensions ----
    dims_raw = plan.get("dimensions") or []
    if not isinstance(dims_raw, list) or not all(isinstance(d, str) for d in dims_raw):
        raise PlanValidationError("dimensions 必须是字符串数组")
    dim_codes = {d.get("code") for d in (metric or {}).get("dimensions", []) if isinstance(d, dict)}
    dimensions: list[str] = []
    for d in dims_raw:
        if d not in dimensions:
            dimensions.append(d)
    if metric is not None:
        bad = [d for d in dimensions if d not in dim_codes]
        if bad:
            raise PlanValidationError(
                f"维度 {'、'.join(bad)} 不属于口径「{metric_name}」的维度"
            )

    # ---- filters ----
    filters_raw = plan.get("filters") or []
    if not isinstance(filters_raw, list):
        raise PlanValidationError("filters 必须是数组")
    check_dims = dim_codes if metric is not None else None
    filters = [_validate_filter(f, check_dims) for f in filters_raw]

    # ---- time_range ----
    tr_raw = plan.get("time_range")
    try:
        time_range = canonical_time_range(tr_raw)
        resolve_time_range(time_range, today=today)
    except ValueError as exc:
        raise PlanValidationError(f"time_range 非法：{exc}") from exc

    # ---- granularity / limit / sort ----
    granularity = plan.get("granularity")
    if granularity is not None and granularity not in GRANULARITIES:
        raise PlanValidationError(f"granularity 必须是 day/month/quarter/year/null，收到：{granularity!r}")

    limit = plan.get("limit")
    if limit is not None:
        if isinstance(limit, bool) or not isinstance(limit, int) or not (1 <= limit <= 1000):
            raise PlanValidationError("limit 必须是 1~1000 的整数或 null")

    sort_raw = plan.get("sort")
    sort: dict[str, str] | None = None
    if sort_raw is not None:
        if not isinstance(sort_raw, dict):
            raise PlanValidationError("sort 必须是对象或 null")
        sfield = sort_raw.get("field")
        sdir = sort_raw.get("direction")
        if sfield != "value":
            raise PlanValidationError("sort.field 只能是 'value'")
        if sdir not in SORT_DIRECTIONS:
            raise PlanValidationError("sort.direction 只能是 desc 或 asc")
        sort = {"field": "value", "direction": sdir}

    ambiguity: dict[str, Any] = {
        "detected": bool(detected),
        "question": amb_question if detected else None,
        "candidates": amb_candidates if detected else [],
    }
    if reason is not None and detected:
        ambiguity["reason"] = reason

    return {
        "intent": intent,
        "metric_id": metric_id,
        "metric_name": metric_name,
        "dimensions": dimensions,
        "filters": filters,
        "time_range": time_range,
        "granularity": granularity,
        "limit": limit,
        "sort": sort,
        "ambiguity": ambiguity,
    }
