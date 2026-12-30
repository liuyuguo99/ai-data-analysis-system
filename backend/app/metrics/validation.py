"""口径字段校验与规范化（B2，确定性规则）。

对应 docs/CONTRACT.md §4.3 MetricCreate / MetricUpdate、§5.1 Metric / Dimension / FilterCondition。

校验顺序：结构/格式 → 引用一致性（表/列存在性）→ 业务规则（formula/time_field 等）。
所有业务校验失败统一抛 ApiError(code, message, status_code=400/404/409)。
"""
from __future__ import annotations

import re
from typing import Any

import duckdb
import sqlglot
from sqlglot import exp
from sqlglot.errors import ParseError

from .. import config
from ..api.errors import ApiError

# 口径 ID：^[a-z][a-z0-9_]{1,63}$
ID_RE = re.compile(r"^[a-z][a-z0-9_]{1,63}$")
# 维度编码：^[a-z][a-z0-9_]{1,31}$
DIM_CODE_RE = re.compile(r"^[a-z][a-z0-9_]{1,31}$")
# 物理字段：表.列
QUALIFIED_FIELD_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*\.[A-Za-z_][A-Za-z0-9_]*$")

FILTER_OPS = {
    "eq", "ne", "in", "not_in", "gt", "gte", "lt", "lte", "between", "is_null", "not_null",
}
SCALAR_FILTER_OPS = {"eq", "ne", "gt", "gte", "lt", "lte"}
METRIC_STATUSES = {"draft", "active", "disabled"}
CREATE_STATUSES = {"draft", "active"}

# metric / snapshot 可编辑字段（快照另含 id/status/version/change_note）
EDITABLE_FIELDS = [
    "name", "aliases", "definition", "base_table", "base_joins", "dimensions", "filters",
    "time_field", "formula", "source_sql", "source_tables", "owner", "unit",
    "is_additive", "precision",
]


def _forbidden_types(names: list[str]) -> tuple[type, ...]:
    out = []
    for n in names:
        t = getattr(exp, n, None)
        if isinstance(t, type) and issubclass(t, exp.Expression):
            out.append(t)
    return tuple(out)


# formula / 表达式内禁止出现的节点（子查询、SELECT、DML/DDL）
_FORMULA_FORBIDDEN_TYPES = _forbidden_types([
    "Select", "Subquery", "Insert", "Update", "Delete", "Drop", "Alter", "Create",
    "Command", "Union", "Intersect", "Except", "With", "CTE", "Pragma", "Merge",
    "Transaction", "Commit", "Rollback", "Copy", "Attach", "Detach", "Grant", "Revoke",
    "Use", "Set", "TruncateTable", "Explain", "Describe", "LoadData",
])

# source_sql 中禁止的写操作节点（根节点允许 Select / Union / Intersect / Except）
_WRITE_TYPES = _forbidden_types([
    "Insert", "Update", "Delete", "Drop", "Alter", "Create", "Command", "Pragma", "Merge",
    "Transaction", "Commit", "Rollback", "Copy", "Attach", "Detach", "Grant", "Revoke",
    "Use", "Set", "TruncateTable", "LoadData",
])


def short_error(exc: Exception, limit: int = 180) -> str:
    """压缩异常信息（去 ANSI 转义与换行），用于中文警告/错误消息。"""
    text = str(exc)
    text = re.sub(r"\x1b\[[0-9;]*m", "", text)
    text = " ".join(text.split())
    return text[:limit] + ("…" if len(text) > limit else "")


def load_db_schema() -> dict[str, set[str]]:
    """读取演示库/已导入表的表→列集合（只读，默认排除 demo_meta）。"""
    if not config.DEMO_DB_PATH.exists():
        raise ApiError(
            "DEMO_DB_NOT_FOUND",
            f"演示库不存在：{config.rel_path(config.DEMO_DB_PATH)}，请先运行 python scripts/gen_demo_data.py",
            500,
        )
    try:
        con = duckdb.connect(str(config.DEMO_DB_PATH), read_only=True)
    except Exception as exc:  # noqa: BLE001
        raise ApiError("DEMO_DB_NOT_FOUND", f"无法打开演示库：{short_error(exc)}", 500)
    try:
        rows = con.execute(
            "SELECT table_name, column_name FROM information_schema.columns "
            "WHERE table_schema = 'main' ORDER BY table_name, ordinal_position"
        ).fetchall()
    except Exception as exc:  # noqa: BLE001
        raise ApiError("DEMO_DB_NOT_FOUND", f"无法读取演示库表结构：{short_error(exc)}", 500)
    finally:
        con.close()
    schema: dict[str, set[str]] = {}
    for table_name, column_name in rows:
        if table_name == "demo_meta":
            continue
        schema.setdefault(str(table_name), set()).add(str(column_name))
    return schema


# ---------------------------------------------------------------------------
# formula / source_sql / 条件表达式
# ---------------------------------------------------------------------------
def validate_formula(formula: Any) -> str:
    """用 sqlglot（DuckDB 方言）校验 formula 为单一聚合/标量表达式，禁止 DML/子查询/分号/注释。"""
    if not isinstance(formula, str) or not formula.strip():
        raise ApiError("INVALID_FORMULA", "formula 不能为空", 400)
    raw = formula.strip()
    if ";" in raw:
        raise ApiError("INVALID_FORMULA", "formula 禁止包含分号或多条语句", 400)
    if "--" in raw or "/*" in raw or "*/" in raw:
        raise ApiError("INVALID_FORMULA", "formula 禁止包含 SQL 注释", 400)
    try:
        trees = [t for t in sqlglot.parse(raw, read="duckdb") if t is not None]
    except ParseError as exc:
        raise ApiError("INVALID_FORMULA", f"formula 不是合法的聚合表达式：{short_error(exc)}", 400)
    except Exception as exc:  # noqa: BLE001
        raise ApiError("INVALID_FORMULA", f"formula 解析失败：{short_error(exc)}", 400)
    if len(trees) != 1:
        raise ApiError("INVALID_FORMULA", "formula 必须为单一表达式，禁止多条语句", 400)
    root = trees[0]
    for node in root.walk():
        if isinstance(node, _FORMULA_FORBIDDEN_TYPES):
            raise ApiError("INVALID_FORMULA", "formula 禁止包含子查询、SELECT 或 DML/DDL 语句", 400)
    return raw


def validate_source_sql(source_sql: Any) -> str:
    """校验参考/审计 SQL：为空允许；非空必须为单条只读 SELECT（可含 WITH）。"""
    if source_sql is None:
        return ""
    if not isinstance(source_sql, str):
        raise ApiError("INVALID_METRIC", "source_sql 必须为字符串", 400)
    raw = source_sql.strip()
    if not raw:
        return ""
    try:
        trees = [t for t in sqlglot.parse(raw, read="duckdb") if t is not None]
    except ParseError as exc:
        raise ApiError("INVALID_METRIC", f"source_sql 不是合法的只读 SELECT：{short_error(exc)}", 400)
    except Exception as exc:  # noqa: BLE001
        raise ApiError("INVALID_METRIC", f"source_sql 解析失败：{short_error(exc)}", 400)
    if len(trees) != 1:
        raise ApiError("INVALID_METRIC", "source_sql 必须为单条只读 SELECT 语句", 400)
    root = trees[0]
    if not isinstance(root, (exp.Select, exp.Union, exp.Intersect, exp.Except)):
        raise ApiError("INVALID_METRIC", "source_sql 必须为单条只读 SELECT 语句", 400)
    for node in root.walk():
        if isinstance(node, _WRITE_TYPES):
            raise ApiError("INVALID_METRIC", "source_sql 禁止包含写操作或 DDL 语句", 400)
    return raw


def validate_condition_expression(text: Any, *, label: str) -> str:
    """校验 join on 等条件表达式（必须为单一布尔表达式，禁止子查询/语句）。"""
    if not isinstance(text, str) or not text.strip():
        raise ApiError("INVALID_METRIC", f"{label} 不能为空", 400)
    raw = text.strip()
    if ";" in raw:
        raise ApiError("INVALID_METRIC", f"{label} 禁止包含分号或多条语句", 400)
    try:
        trees = [t for t in sqlglot.parse(raw, read="duckdb") if t is not None]
    except ParseError as exc:
        raise ApiError("INVALID_METRIC", f"{label} 不是合法表达式：{short_error(exc)}", 400)
    if len(trees) != 1:
        raise ApiError("INVALID_METRIC", f"{label} 必须为单一条件表达式", 400)
    for node in trees[0].walk():
        if isinstance(node, _FORMULA_FORBIDDEN_TYPES):
            raise ApiError("INVALID_METRIC", f"{label} 禁止包含子查询或语句", 400)
    return raw


# ---------------------------------------------------------------------------
# 基础规范化
# ---------------------------------------------------------------------------
def _is_scalar(value: Any) -> bool:
    return isinstance(value, (str, int, float, bool))


def _norm_aliases(raw: Any) -> list[str]:
    if raw is None:
        return []
    if not isinstance(raw, list):
        raise ApiError("INVALID_METRIC", "aliases 必须为字符串数组", 400)
    out: list[str] = []
    for item in raw:
        if not isinstance(item, str):
            raise ApiError("INVALID_METRIC", "aliases 必须为字符串数组", 400)
        s = item.strip()
        if s and s not in out:
            out.append(s)
    return out


def _norm_source_tables(raw: Any, base_table: str) -> list[str]:
    if raw is None:
        return [base_table]
    if not isinstance(raw, list):
        raise ApiError("INVALID_METRIC", "source_tables 必须为字符串数组", 400)
    out: list[str] = []
    for item in raw:
        if not isinstance(item, str) or not item.strip():
            raise ApiError("INVALID_METRIC", "source_tables 必须为非空字符串数组", 400)
        s = item.strip()
        if s not in out:
            out.append(s)
    return out


def _norm_owner(raw: Any) -> str:
    if raw is None:
        return "owner"
    if not isinstance(raw, str):
        raise ApiError("INVALID_METRIC", "owner 必须为字符串", 400)
    s = raw.strip()
    return s or "owner"


def _norm_unit(raw: Any) -> str:
    if raw is None:
        return ""
    if not isinstance(raw, str):
        raise ApiError("INVALID_METRIC", "unit 必须为字符串", 400)
    return raw.strip()


def _norm_is_additive(raw: Any) -> bool:
    if raw is None:
        return True
    if isinstance(raw, bool):
        return raw
    if isinstance(raw, int) and raw in (0, 1):
        return bool(raw)
    raise ApiError("INVALID_METRIC", "is_additive 必须为布尔值", 400)


def _norm_precision(raw: Any) -> int:
    if raw is None:
        return 0
    if isinstance(raw, bool) or not isinstance(raw, int):
        raise ApiError("INVALID_METRIC", "precision 必须为 0~6 的整数", 400)
    if raw < 0 or raw > 6:
        raise ApiError("INVALID_METRIC", "precision 必须在 0~6 之间", 400)
    return raw


def normalize_change_note(raw: Any, default: str) -> str:
    if raw is None:
        return default
    if not isinstance(raw, str):
        raise ApiError("INVALID_METRIC", "change_note 必须为字符串", 400)
    s = raw.strip()
    return s or default


def validate_metric_id(raw_id: Any) -> str:
    """校验显式传入的 id（空字符串视为未传，返回 ""）。"""
    if raw_id is None:
        return ""
    if not isinstance(raw_id, str):
        raise ApiError("INVALID_METRIC", "id 必须为字符串", 400)
    rid = raw_id.strip()
    if not rid:
        return ""
    if not ID_RE.fullmatch(rid):
        raise ApiError("INVALID_METRIC", "id 格式非法：需匹配 ^[a-z][a-z0-9_]{1,63}$", 400)
    return rid


# ---------------------------------------------------------------------------
# joins / dimensions / filters / time_field
# ---------------------------------------------------------------------------
def _norm_joins(raw: Any, schema: dict[str, set[str]], label: str) -> list[dict[str, str]]:
    if raw is None:
        return []
    if not isinstance(raw, list):
        raise ApiError("INVALID_METRIC", f"{label} 必须为数组", 400)
    out: list[dict[str, str]] = []
    for idx, item in enumerate(raw):
        if not isinstance(item, dict):
            raise ApiError("INVALID_METRIC", f"{label}[{idx}] 必须为 {{table, on}} 对象", 400)
        table = item.get("table")
        on = item.get("on")
        if not isinstance(table, str) or not table.strip():
            raise ApiError("INVALID_METRIC", f"{label}[{idx}].table 不能为空", 400)
        table = table.strip()
        if not isinstance(on, str) or not on.strip():
            raise ApiError("INVALID_METRIC", f"{label}[{idx}].on 不能为空", 400)
        if table not in schema:
            raise ApiError("TABLE_NOT_FOUND", f"表不存在：{table}", 400)
        on_sql = validate_condition_expression(on, label=f"{label}[{idx}].on")
        out.append({"table": table, "on": on_sql})
    return out


def _norm_dimensions(
    raw: Any,
    base_table: str,
    base_joins: list[dict[str, str]],
    schema: dict[str, set[str]],
) -> list[dict[str, Any]]:
    if raw is None:
        return []
    if not isinstance(raw, list):
        raise ApiError("INVALID_METRIC", "dimensions 必须为数组", 400)
    base_allowed = {base_table} | {j["table"] for j in base_joins}
    out: list[dict[str, Any]] = []
    seen_codes: set[str] = set()
    for idx, item in enumerate(raw):
        if not isinstance(item, dict):
            raise ApiError("INVALID_METRIC", f"dimensions[{idx}] 必须为对象", 400)
        code_raw = item.get("code")
        if not isinstance(code_raw, str) or not DIM_CODE_RE.fullmatch(code_raw.strip()):
            raise ApiError(
                "INVALID_METRIC",
                f"dimensions[{idx}].code 格式非法：需匹配 ^[a-z][a-z0-9_]{{1,31}}$",
                400,
            )
        code = code_raw.strip()
        if code in seen_codes:
            raise ApiError("INVALID_METRIC", f"dimensions.code 重复：{code}", 400)
        name_raw = item.get("name")
        if not isinstance(name_raw, str) or not name_raw.strip():
            raise ApiError("INVALID_METRIC", f"dimensions[{idx}].name 不能为空", 400)
        name = name_raw.strip()
        joins = _norm_joins(item.get("joins"), schema, f"dimensions[{idx}].joins")
        allowed_tables = base_allowed | {j["table"] for j in joins}

        field_raw = item.get("field")
        if not isinstance(field_raw, str) or not QUALIFIED_FIELD_RE.fullmatch(field_raw.strip()):
            raise ApiError("INVALID_METRIC", f"dimensions[{idx}].field 必须为 表.列 格式", 400)
        field = field_raw.strip()
        field_table = field.split(".", 1)[0]
        if field_table not in allowed_tables:
            raise ApiError(
                "INVALID_METRIC",
                f"dimensions[{idx}].field 的表 {field_table} 未在 base_table/base_joins/dimension.joins 中声明",
                400,
            )

        label_raw = item.get("label_field")
        label_field: str | None = None
        if label_raw is not None and not (isinstance(label_raw, str) and not label_raw.strip()):
            if not isinstance(label_raw, str) or not QUALIFIED_FIELD_RE.fullmatch(label_raw.strip()):
                raise ApiError("INVALID_METRIC", f"dimensions[{idx}].label_field 必须为 表.列 格式或 null", 400)
            label_field = label_raw.strip()
            label_table = label_field.split(".", 1)[0]
            if label_table not in allowed_tables:
                raise ApiError(
                    "INVALID_METRIC",
                    f"dimensions[{idx}].label_field 的表 {label_table} 未在 base_table/base_joins/dimension.joins 中声明",
                    400,
                )

        seen_codes.add(code)
        out.append({
            "code": code,
            "name": name,
            "field": field,
            "label_field": label_field,
            "joins": joins,
        })
    return out


def _norm_filters(raw: Any, allowed_tables: set[str]) -> list[dict[str, Any]]:
    if raw is None:
        return []
    if not isinstance(raw, list):
        raise ApiError("INVALID_METRIC", "filters 必须为数组", 400)
    out: list[dict[str, Any]] = []
    for idx, item in enumerate(raw):
        if not isinstance(item, dict):
            raise ApiError("INVALID_METRIC", f"filters[{idx}] 必须为对象", 400)
        field_raw = item.get("field")
        if not isinstance(field_raw, str) or not QUALIFIED_FIELD_RE.fullmatch(field_raw.strip()):
            raise ApiError("INVALID_METRIC", f"filters[{idx}].field 必须为 表.列 格式", 400)
        field = field_raw.strip()
        table = field.split(".", 1)[0]
        if table not in allowed_tables:
            raise ApiError("INVALID_METRIC", f"filters[{idx}].field 的表 {table} 未在口径关联表中声明", 400)
        op = item.get("op")
        if not isinstance(op, str) or op not in FILTER_OPS:
            raise ApiError("INVALID_METRIC", f"filters[{idx}].op 非法：{op!r}", 400)
        value = item.get("value")
        if op in SCALAR_FILTER_OPS:
            if not _is_scalar(value):
                raise ApiError("INVALID_METRIC", f"filters[{idx}].value 在 op={op} 时必须为标量", 400)
        elif op in ("in", "not_in"):
            if not isinstance(value, list) or len(value) == 0 or not all(_is_scalar(v) for v in value):
                raise ApiError("INVALID_METRIC", f"filters[{idx}].value 在 op={op} 时必须为非空标量数组", 400)
        elif op == "between":
            if not isinstance(value, list) or len(value) != 2 or not all(_is_scalar(v) for v in value):
                raise ApiError("INVALID_METRIC", f"filters[{idx}].value 在 op=between 时必须为 [low, high]", 400)
        elif op in ("is_null", "not_null"):
            if value is not None:
                raise ApiError("INVALID_METRIC", f"filters[{idx}].value 在 op={op} 时必须为 null", 400)
        semantic_raw = item.get("semantic")
        semantic: str | None = None
        if semantic_raw is not None:
            if not isinstance(semantic_raw, str):
                raise ApiError("INVALID_METRIC", f"filters[{idx}].semantic 必须为字符串或 null", 400)
            semantic = semantic_raw.strip() or None
        out.append({"field": field, "op": op, "value": value, "semantic": semantic})
    return out


def _norm_time_field(
    raw: Any,
    base_table: str,
    base_joins: list[dict[str, str]],
    schema: dict[str, set[str]],
) -> str:
    if not isinstance(raw, str) or not QUALIFIED_FIELD_RE.fullmatch(raw.strip()):
        raise ApiError("INVALID_TIME_FIELD", "time_field 必须为 表.列 格式", 400)
    tf = raw.strip()
    table, column = tf.split(".", 1)
    allowed = {base_table} | {j["table"] for j in base_joins}
    if table not in allowed:
        raise ApiError("INVALID_TIME_FIELD", f"time_field 必须属于 base_table 或 base_joins 中的表：{tf}", 400)
    columns = schema.get(table)
    if columns is not None and column not in columns:
        raise ApiError("INVALID_TIME_FIELD", f"时间字段不存在：{tf}", 400)
    return tf


# ---------------------------------------------------------------------------
# 汇总校验入口
# ---------------------------------------------------------------------------
def validate_metric_fields(raw: dict[str, Any], schema: dict[str, set[str]]) -> dict[str, Any]:
    """校验并规范化口径的可编辑字段（不含 id/status/change_note/confirmed）。"""
    name_raw = raw.get("name")
    if not isinstance(name_raw, str) or not name_raw.strip():
        raise ApiError("INVALID_METRIC", "name 不能为空", 400)
    name = name_raw.strip()
    if len(name) > 100:
        raise ApiError("INVALID_METRIC", "name 长度不能超过 100 个字符", 400)

    aliases = _norm_aliases(raw.get("aliases"))

    definition_raw = raw.get("definition")
    if not isinstance(definition_raw, str) or not definition_raw.strip():
        raise ApiError("INVALID_METRIC", "definition 不能为空", 400)
    definition = definition_raw.strip()

    base_raw = raw.get("base_table")
    if not isinstance(base_raw, str) or not base_raw.strip():
        raise ApiError("INVALID_METRIC", "base_table 不能为空", 400)
    base_table = base_raw.strip()
    if base_table not in schema:
        raise ApiError("TABLE_NOT_FOUND", f"表不存在：{base_table}", 400)

    base_joins = _norm_joins(raw.get("base_joins"), schema, "base_joins")
    dimensions = _norm_dimensions(raw.get("dimensions"), base_table, base_joins, schema)

    allowed_tables = {base_table} | {j["table"] for j in base_joins}
    for dim in dimensions:
        for j in dim["joins"]:
            allowed_tables.add(j["table"])

    filters = _norm_filters(raw.get("filters"), allowed_tables)
    time_field = _norm_time_field(raw.get("time_field"), base_table, base_joins, schema)
    formula = validate_formula(raw.get("formula"))
    source_sql = validate_source_sql(raw.get("source_sql"))
    source_tables = _norm_source_tables(raw.get("source_tables"), base_table)
    owner = _norm_owner(raw.get("owner"))
    unit = _norm_unit(raw.get("unit"))
    is_additive = _norm_is_additive(raw.get("is_additive"))
    precision = _norm_precision(raw.get("precision"))

    return {
        "name": name,
        "aliases": aliases,
        "definition": definition,
        "base_table": base_table,
        "base_joins": base_joins,
        "dimensions": dimensions,
        "filters": filters,
        "time_field": time_field,
        "formula": formula,
        "source_sql": source_sql,
        "source_tables": source_tables,
        "owner": owner,
        "unit": unit,
        "is_additive": is_additive,
        "precision": precision,
    }
