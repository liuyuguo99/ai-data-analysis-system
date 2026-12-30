"""确定性 SQL 编译器（CONTRACT §7.3）。

按「口径固定过滤 + 用户筛选 + 时间范围 + 维度分组 + 聚合公式」生成只读 SELECT；
维度关联统一 LEFT JOIN、base_joins 为 INNER JOIN；结果列命名/排序/limit 遵循 §7.3.3/7.3.4。
"""
from __future__ import annotations

import re
from datetime import date
from typing import Any

from ..api.errors import ApiError
from .time_range import get_as_of_date, resolve_time_range, sql_time_predicate

_IDENT_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
_QUALIFIED_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*\.[A-Za-z_][A-Za-z0-9_]*$")
_DANGEROUS_FRAGMENT_RE = re.compile(r"(;|--|/\*|\*/)")
_FORBIDDEN_WORD_RE = re.compile(
    r"\b(INSERT|UPDATE|DELETE|DROP|ALTER|CREATE|TRUNCATE|REPLACE|MERGE|ATTACH|DETACH|"
    r"COPY|PRAGMA|CALL|EXPORT|IMPORT|INSTALL|LOAD|GRANT|REVOKE|VACUUM)\b",
    re.I,
)
_PERIOD_LABELS = {"day": "日期", "month": "月份", "quarter": "季度", "year": "年份"}


def _check_table(name: Any, what: str = "表") -> str:
    if not isinstance(name, str) or not _IDENT_RE.match(name):
        raise ApiError("SQL_NOT_ALLOWED", f"{what}名称非法：{name!r}", 400)
    return name


def _check_qualified(name: Any, what: str = "字段") -> str:
    if not isinstance(name, str) or not _QUALIFIED_RE.match(name):
        raise ApiError("SQL_NOT_ALLOWED", f"{what}名称非法：{name!r}", 400)
    return name


def _check_fragment(fragment: Any, what: str) -> str:
    if not isinstance(fragment, str) or not fragment.strip():
        raise ApiError("SQL_NOT_ALLOWED", f"{what}不能为空", 400)
    s = fragment.strip()
    if _DANGEROUS_FRAGMENT_RE.search(s) or _FORBIDDEN_WORD_RE.search(s):
        raise ApiError("SQL_NOT_ALLOWED", f"{what}包含非法片段（禁止分号/注释/写操作）", 400)
    return s


def sql_literal(value: Any) -> str:
    """转义字面量绑定（防注入）。"""
    if value is None:
        return "NULL"
    if isinstance(value, bool):
        return "TRUE" if value else "FALSE"
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        if isinstance(value, float) and (value != value or value in (float("inf"), float("-inf"))):
            raise ApiError("SQL_NOT_ALLOWED", "筛选值包含非法数值（NaN/Inf）", 400)
        return str(value)
    if isinstance(value, str):
        return "'" + value.replace("'", "''") + "'"
    raise ApiError("SQL_NOT_ALLOWED", f"不支持的筛选值类型：{type(value).__name__}", 400)


def _compile_fixed_filter(cond: dict[str, Any]) -> str:
    field = _check_qualified(cond.get("field"), "口径固定过滤字段")
    op = cond.get("op")
    value = cond.get("value")
    if op == "eq":
        return f"{field} = {sql_literal(value)}"
    if op == "ne":
        return f"{field} <> {sql_literal(value)}"
    if op == "in":
        if not isinstance(value, (list, tuple)) or not value:
            raise ApiError("SQL_NOT_ALLOWED", f"固定过滤 {field} 的 in 值非法", 400)
        return f"{field} IN ({', '.join(sql_literal(v) for v in value)})"
    if op == "not_in":
        if not isinstance(value, (list, tuple)) or not value:
            raise ApiError("SQL_NOT_ALLOWED", f"固定过滤 {field} 的 not_in 值非法", 400)
        return f"{field} NOT IN ({', '.join(sql_literal(v) for v in value)})"
    if op == "between":
        if not isinstance(value, (list, tuple)) or len(value) != 2:
            raise ApiError("SQL_NOT_ALLOWED", f"固定过滤 {field} 的 between 值非法", 400)
        return f"{field} BETWEEN {sql_literal(value[0])} AND {sql_literal(value[1])}"
    if op == "is_null":
        return f"{field} IS NULL"
    if op == "not_null":
        return f"{field} IS NOT NULL"
    symbols = {"gt": ">", "gte": ">=", "lt": "<", "lte": "<="}
    if op in symbols:
        return f"{field} {symbols[op]} {sql_literal(value)}"
    raise ApiError("SQL_NOT_ALLOWED", f"不支持的固定过滤操作符：{op!r}", 400)


def _compile_user_filter(cond: dict[str, Any], dim: dict[str, Any]) -> str:
    field = _check_qualified(dim.get("field"), f"维度 {dim.get('code')} 字段")
    label = dim.get("label_field")
    if label:
        label = _check_qualified(label, f"维度 {dim.get('code')} 标签字段")
    op = cond.get("op")
    value = cond.get("value")

    if op == "eq":
        lit = sql_literal(value)
        if label and isinstance(value, str):
            return f"({label} = {lit} OR {field} = {lit})"
        return f"{field} = {lit}"
    if op == "in":
        lits = ", ".join(sql_literal(v) for v in value)
        if label and all(isinstance(v, str) for v in value):
            return f"({label} IN ({lits}) OR {field} IN ({lits}))"
        return f"{field} IN ({lits})"
    if op == "ne":
        return f"{field} <> {sql_literal(value)}"
    if op == "not_in":
        lits = ", ".join(sql_literal(v) for v in value)
        return f"{field} NOT IN ({lits})"
    if op == "between":
        return f"{field} BETWEEN {sql_literal(value[0])} AND {sql_literal(value[1])}"
    if op == "is_null":
        return f"{field} IS NULL"
    if op == "not_null":
        return f"{field} IS NOT NULL"
    symbols = {"gt": ">", "gte": ">=", "lt": "<", "lte": "<="}
    if op in symbols:
        return f"{field} {symbols[op]} {sql_literal(value)}"
    raise ApiError("SQL_NOT_ALLOWED", f"不支持的筛选操作符：{op!r}", 400)


def compile_sql(
    metric: dict[str, Any],
    plan: dict[str, Any],
    guardrails: dict[str, Any] | None = None,
    today: date | None = None,
) -> dict[str, Any]:
    """编译 QueryPlan → 只读 SQL 与结果列元数据。"""
    guard = guardrails or {}
    try:
        max_rows = int(guard.get("max_rows") or 1000)
    except (TypeError, ValueError):
        max_rows = 1000
    if max_rows < 1:
        max_rows = 1
    plan_limit = plan.get("limit")
    effective_limit = min(int(plan_limit), max_rows) if plan_limit else max_rows
    if effective_limit < 1:
        effective_limit = 1

    today = today or get_as_of_date()
    dimensions = [d for d in (metric.get("dimensions") or []) if isinstance(d, dict) and d.get("code")]
    dims_by_code = {d["code"]: d for d in dimensions}
    plan_dims = list(plan.get("dimensions") or [])
    seen_dims: list[str] = []
    for code in plan_dims:
        if code not in dims_by_code:
            raise ApiError("SQL_NOT_ALLOWED", f"口径「{metric.get('name')}」不支持维度：{code}", 400)
        if code not in seen_dims:
            seen_dims.append(code)
    plan_filters = list(plan.get("filters") or [])
    for f in plan_filters:
        if f.get("field") not in dims_by_code:
            raise ApiError("SQL_NOT_ALLOWED", f"口径「{metric.get('name')}」不支持筛选字段：{f.get('field')}", 400)
    used_codes = set(seen_dims) | {f["field"] for f in plan_filters}

    # ---- FROM / JOIN ----
    base_table = _check_table(metric.get("base_table"), "主表")
    joined: set[str] = {base_table}
    join_sql: list[str] = []
    for bj in metric.get("base_joins") or []:
        if not isinstance(bj, dict):
            continue
        t = _check_table(bj.get("table"), "base_joins 表")
        on = _check_fragment(bj.get("on"), "base_joins 关联条件")
        if t in joined:
            continue
        joined.add(t)
        join_sql.append(f"INNER JOIN {t} ON {on}")
    for dim in dimensions:
        if dim.get("code") not in used_codes:
            continue
        for j in dim.get("joins") or []:
            if not isinstance(j, dict):
                continue
            t = _check_table(j.get("table"), "维度关联表")
            on = _check_fragment(j.get("on"), "维度关联条件")
            if t in joined:
                continue
            joined.add(t)
            join_sql.append(f"LEFT JOIN {t} ON {on}")

    # ---- SELECT 列（命名严格按 §7.3.3）----
    select_exprs: list[str] = []
    columns: list[dict[str, Any]] = []
    group_aliases: list[str] = []

    granularity = plan.get("granularity")
    time_field = metric.get("time_field")
    if granularity:
        if granularity not in _PERIOD_LABELS:
            raise ApiError("SQL_NOT_ALLOWED", f"不支持的时间粒度：{granularity}", 400)
        tf = _check_qualified(time_field, "时间字段")
        if granularity == "day":
            period_expr = f"strftime({tf}, '%Y-%m-%d')"
        elif granularity == "quarter":
            period_expr = f"strftime({tf}, '%Y') || '-Q' || CAST(quarter({tf}) AS VARCHAR)"
        elif granularity == "year":
            period_expr = f"strftime({tf}, '%Y')"
        else:
            period_expr = f"strftime({tf}, '%Y-%m')"
        select_exprs.append(f"{period_expr} AS period")
        columns.append(
            {"name": "period", "label": _PERIOD_LABELS[granularity], "type": "string", "unit": None}
        )
        group_aliases.append("period")

    for code in seen_dims:
        dim = dims_by_code[code]
        field = _check_qualified(dim.get("field"), f"维度 {code} 字段")
        dim_label = dim.get("name") or code
        select_exprs.append(f"{field} AS {code}")
        columns.append({"name": code, "label": dim_label, "type": "string", "unit": None})
        group_aliases.append(code)
        label_field = dim.get("label_field")
        if label_field:
            lf = _check_qualified(label_field, f"维度 {code} 标签字段")
            label_alias = f"{code}_name"
            select_exprs.append(f"{lf} AS {label_alias}")
            columns.append(
                {"name": label_alias, "label": f"{dim_label}名称", "type": "string", "unit": None}
            )
            group_aliases.append(label_alias)

    formula = _check_fragment(metric.get("formula"), "聚合表达式")
    select_exprs.append(f"{formula} AS value")
    columns.append(
        {
            "name": "value",
            "label": metric.get("name") or "指标值",
            "type": "number",
            "unit": metric.get("unit") or None,
        }
    )

    # ---- WHERE ----
    where_parts: list[str] = []
    fixed_msgs: list[str] = []
    for f in metric.get("filters") or []:
        if not isinstance(f, dict):
            continue
        where_parts.append(_compile_fixed_filter(f))
        semantic = f.get("semantic")
        if isinstance(semantic, str) and semantic.strip():
            msg = semantic.strip()
            for prefix in ("固定过滤：", "固定过滤:", "固定过滤 "):
                if msg.startswith(prefix):
                    msg = msg[len(prefix):].strip()
                    break
            fixed_msgs.append(msg)
        else:
            fixed_msgs.append(f"{f.get('field')} {f.get('op')} {f.get('value')}")
    for f in plan_filters:
        where_parts.append(_compile_user_filter(f, dims_by_code[f["field"]]))
    time_range = plan.get("time_range")
    time_pred = None
    if time_range is not None:
        try:
            time_pred = sql_time_predicate(time_field, time_range, today=today)
        except ValueError as exc:
            raise ApiError("SQL_NOT_ALLOWED", f"时间范围编译失败：{exc}", 400) from exc
        if time_pred:
            where_parts.append(time_pred)

    # ---- GROUP BY / ORDER BY / LIMIT ----
    sql_parts = ["SELECT " + ", ".join(select_exprs)]
    from_sql = f"FROM {base_table}"
    if join_sql:
        from_sql += " " + " ".join(join_sql)
    sql_parts.append(from_sql)
    if where_parts:
        sql_parts.append("WHERE " + " AND ".join(where_parts))
    if group_aliases:
        sql_parts.append("GROUP BY " + ", ".join(str(i + 1) for i in range(len(group_aliases))))

    order_terms: list[str] = []
    sort = plan.get("sort")
    if sort:
        direction = "ASC" if sort.get("direction") == "asc" else "DESC"
        order_terms.append(f"value {direction} NULLS LAST")
        order_terms.extend(f"{alias} ASC NULLS LAST" for alias in group_aliases)
    elif group_aliases:
        order_terms.extend(f"{alias} ASC NULLS LAST" for alias in group_aliases)
    if order_terms:
        sql_parts.append("ORDER BY " + ", ".join(order_terms))
    sql_parts.append(f"LIMIT {effective_limit + 1}")
    sql = " ".join(sql_parts)

    return {
        "sql": sql,
        "columns": columns,
        "column_names": [c["name"] for c in columns],
        "effective_limit": effective_limit,
        "max_rows": max_rows,
        "plan_limit": plan_limit,
        "time_bounds": resolve_time_range(time_range, today=today) if time_range is not None else None,
        "fixed_filter_messages": fixed_msgs,
        "group_aliases": group_aliases,
    }
