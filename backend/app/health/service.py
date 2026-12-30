"""数据体检服务层（B1）：种子化、规则 CRUD/校验、执行落库、报告与导出。"""
from __future__ import annotations

import html
import json
import math
import re
import sqlite3
import time
import uuid
from datetime import date
from typing import Any

from .. import config, storage
from .engine import (
    DEFAULT_THRESHOLDS,
    ISSUE_STATUSES,
    RULE_TYPES,
    SEVERITIES,
    RuleExecutionError,
    evaluate_rule,
    num_out,
    to_jsonable,
)

RULE_ID_PATTERN = re.compile(r"^[a-z][a-z0-9_]{2,63}$")
RULE_ID_AUTO_PREFIX = "hr_"

RULE_TYPE_LABELS: dict[str, str] = {
    "null_rate": "空值率",
    "uniqueness": "唯一性",
    "enum_domain": "枚举值域",
    "value_range": "数值范围/异常",
    "freshness": "时间新鲜度",
    "row_volume": "行数波动",
    "cross_table_consistency": "跨表一致性",
    "diff_consistency": "对拍差异",
}

SEVERITY_LABELS: dict[str, str] = {"high": "高", "medium": "中", "low": "低"}
ISSUE_STATUS_LABELS: dict[str, str] = {"open": "待处理", "ignored": "已忽略", "resolved": "已处理"}

SUGGESTIONS: dict[str, str] = {
    "null_rate": "核查空值产生的业务环节（必填字段漏采/同步缺失），在上游补全或设置默认值；确属允许可空时应评估调整阈值。",
    "uniqueness": "核查重复记录来源（重复同步/补录），按业务规则去重；高频重复键建议加固唯一约束。",
    "enum_domain": "核对未登记值的产生来源（上游系统字典漂移/人工录入），统一枚举字典并在入口做值域校验，历史脏值按映射清洗。",
    "value_range": "排查越界记录的业务与录入来源（手工改数/单位换算/时间逻辑错误），修正异常值并在写入层增加范围与时间先后校验。",
    "freshness": "检查数据同步/抽取任务是否停滞，确认上游数据是否停更并修复调度；若业务允许延迟可适当放宽阈值。",
    "row_volume": "核查该月数据缺失原因（抽取失败、分区漏导、业务骤降），比对上游源表行数并补数；确认属业务波动时再调整阈值或基线月数。",
    "cross_table_consistency": "按月核对主子表口径（主表状态与子表环节记录），定位缺失/多余记录并修复，统一两表状态更新事务。",
    "diff_consistency": "核对两侧数据来源与口径差异，定位键缺失/字段不一致/聚合差异的原因并修正后重新对拍。",
}

ORPHAN_SUGGESTION = (
    "核查子表外键值的来源与同步顺序，清理或回补父表缺失记录；在写入链路补充外键存在性校验。"
)


def _api_error(code: str, message: str, status_code: int = 400):
    """延迟导入 ApiError，避免 app.api 与 app.health 之间的循环导入。"""
    from ..api.errors import ApiError

    return ApiError(code, message, status_code)


def _config_error(message: str):
    return _api_error("INVALID_RULE_CONFIG", message, 400)


def _json_or(raw: Any, default: Any) -> Any:
    if raw is None:
        return default
    if isinstance(raw, (dict, list)):
        return raw
    try:
        return json.loads(raw)
    except Exception:  # noqa: BLE001
        return default


# ---------------------------------------------------------------------------
# 种子化
# ---------------------------------------------------------------------------


def ensure_seed_rules(con=None) -> int:
    """``health_rules`` 为空时从 data/seed_health_rules.json 导入默认规则（保留 id）。

    - 幂等：表非空时直接返回 0
    - 返回本次实际插入的行数
    - 传入 ``con`` 时由调用方负责提交；不传则自建连接并提交
    """
    if con is None:
        with storage.meta_conn() as c:
            return _ensure_seed_rules(c)
    return _ensure_seed_rules(con)


def _ensure_seed_rules(con: sqlite3.Connection) -> int:
    count = int(con.execute("SELECT COUNT(*) FROM health_rules").fetchone()[0] or 0)
    if count > 0:
        return 0
    path = config.SEED_HEALTH_RULES_PATH
    if not getattr(path, "exists", lambda: False)():
        return 0
    try:
        doc = json.loads(path.read_text(encoding="utf-8"))
    except Exception as exc:  # noqa: BLE001
        raise _api_error("INTERNAL_ERROR", f"读取默认体检规则模板失败：{exc}", 500) from exc
    rules = doc.get("rules") or []
    now = storage.now_iso()
    inserted = 0
    for r in rules:
        rt = r.get("rule_type")
        threshold = r.get("threshold")
        if threshold is None:
            threshold = DEFAULT_THRESHOLDS.get(rt, 0)
        cur = con.execute(
            "INSERT OR IGNORE INTO health_rules "
            "(id, name, table_name, column_name, rule_type, threshold, params_json, severity, "
            " enabled, is_default, description, created_at, updated_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                r["id"],
                r["name"],
                r["table"],
                r.get("column"),
                rt,
                float(threshold),
                json.dumps(r.get("params") or {}, ensure_ascii=False),
                r.get("severity") or "medium",
                1 if r.get("enabled", True) else 0,
                1 if r.get("is_default", True) else 0,
                r.get("description") or "",
                now,
                now,
            ),
        )
        inserted += max(cur.rowcount, 0)
    return inserted


# ---------------------------------------------------------------------------
# 行转换
# ---------------------------------------------------------------------------


def _rule_from_row(row: sqlite3.Row) -> dict[str, Any]:
    params = _json_or(row["params_json"], {})
    if not isinstance(params, dict):
        params = {}
    return {
        "id": row["id"],
        "name": row["name"],
        "table": row["table_name"],
        "column": row["column_name"],
        "rule_type": row["rule_type"],
        "threshold": num_out(row["threshold"]),
        "params": params,
        "severity": row["severity"],
        "enabled": bool(row["enabled"]),
        "is_default": bool(row["is_default"]),
        "description": row["description"] or "",
        "created_at": row["created_at"],
        "updated_at": row["updated_at"],
    }


def _issue_from_row(row: sqlite3.Row) -> dict[str, Any]:
    evidence = _json_or(row["evidence_json"], {})
    if not isinstance(evidence, dict):
        evidence = {}
    return {
        "id": row["id"],
        "run_id": row["run_id"],
        "rule_id": row["rule_id"],
        "rule_type": row["rule_type"],
        "table": row["table_name"],
        "column": row["column_name"],
        "severity": row["severity"],
        "title": row["title"],
        "description": row["description"] or "",
        "evidence_json": evidence,
        "suggestion": row["suggestion"] or "",
        "status": row["status"],
        "created_at": row["created_at"],
    }


# ---------------------------------------------------------------------------
# DuckDB schema 检查（规则配置校验用）
# ---------------------------------------------------------------------------


def _open_demo_read():
    try:
        return storage.get_demo_conn(read_only=True)
    except FileNotFoundError as exc:
        raise _api_error("DEMO_DB_NOT_FOUND", str(exc), 500) from exc


def _existing_tables(con) -> set[str]:
    rows = con.execute(
        "SELECT table_name FROM duckdb_tables() WHERE schema_name = 'main'"
    ).fetchall()
    return {r[0] for r in rows if r[0] != "demo_meta"}


def _table_columns(con, table: str) -> dict[str, str]:
    rows = con.execute(
        "SELECT column_name, data_type FROM duckdb_columns() "
        "WHERE schema_name = 'main' AND table_name = ? ORDER BY column_index",
        [table],
    ).fetchall()
    return {r[0]: r[1] for r in rows}


# ---------------------------------------------------------------------------
# 规则配置校验（CONTRACT §4.2 / §6）
# ---------------------------------------------------------------------------


def _is_real_number(v: Any) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(float(v))


def _require_column(rule: dict[str, Any], msg: str) -> None:
    if not rule.get("column"):
        raise _config_error(msg)


def validate_rule_config(rule: dict[str, Any]) -> dict[str, Any]:
    """校验并规范化一条规则配置（不落库）。失败抛 400 INVALID_RULE_CONFIG。"""
    if not isinstance(rule, dict):
        raise _config_error("规则配置必须是对象")

    name = rule.get("name")
    if not isinstance(name, str) or not name.strip():
        raise _config_error("规则名称 name 不能为空")
    name = name.strip()

    table = rule.get("table")
    if not isinstance(table, str) or not table.strip():
        raise _config_error("规则所属表 table 不能为空")
    table = table.strip()

    rule_type = rule.get("rule_type")
    if rule_type not in RULE_TYPES:
        raise _config_error(
            f"rule_type 非法：{rule_type}（可选：{', '.join(RULE_TYPES)}）"
        )

    severity = rule.get("severity") or "medium"
    if severity not in SEVERITIES:
        raise _config_error("severity 只能是 high / medium / low")

    params_raw = rule.get("params")
    params: dict[str, Any] = {} if params_raw is None else params_raw
    if not isinstance(params, dict):
        raise _config_error("params 必须是 JSON 对象")

    threshold_raw = rule.get("threshold")
    if threshold_raw is None:
        threshold: float = float(DEFAULT_THRESHOLDS[rule_type])
    else:
        if not _is_real_number(threshold_raw):
            raise _config_error("threshold 必须是有限数字")
        threshold = float(threshold_raw)
        if rule_type in ("null_rate", "row_volume"):
            if not (0.0 <= threshold <= 1.0):
                raise _config_error(f"{rule_type} 的 threshold 取值范围为 0~1")
        elif threshold < 0:
            raise _config_error("threshold 不能为负数")
    threshold = float(num_out(threshold))

    column = rule.get("column")
    if column is not None:
        if not isinstance(column, str):
            raise _config_error("column 必须是字符串或 null")
        column = column.strip() or None

    existing: set[str] = set()
    con = _open_demo_read()
    try:
        existing = _existing_tables(con)
        if table not in existing:
            raise _config_error(f"表不存在：{table}")
        cols = _table_columns(con, table)
        if column is not None and column not in cols:
            raise _config_error(f"列不存在：{table}.{column}")

        if rule_type == "null_rate":
            _require_column(rule | {"column": column}, "null_rate 规则必须指定 column")

        elif rule_type == "uniqueness":
            key_cols = params.get("key_columns")
            if key_cols is None:
                if not column:
                    raise _config_error(
                        "uniqueness 规则需指定 column，或通过 params.key_columns 指定组合键"
                    )
            else:
                if not isinstance(key_cols, list) or not key_cols:
                    raise _config_error("params.key_columns 必须是非空字符串数组")
                for k in key_cols:
                    if not isinstance(k, str) or not k.strip():
                        raise _config_error("params.key_columns 元素必须是列名（非空字符串）")
                    if k not in cols:
                        raise _config_error(f"组合键列不存在：{table}.{k}")

        elif rule_type == "enum_domain":
            _require_column(rule | {"column": column}, "enum_domain 规则必须指定 column")
            allowed = params.get("allowed_values")
            if not isinstance(allowed, list) or not allowed:
                raise _config_error("enum_domain 规则必须提供非空的 params.allowed_values 数组")
            for v in allowed:
                if v is None or isinstance(v, (list, dict)):
                    raise _config_error("params.allowed_values 元素必须是标量值（字符串/数字）")

        elif rule_type == "value_range":
            _require_column(rule | {"column": column}, "value_range 规则必须指定 column")
            has_min = params.get("min") is not None
            has_max = params.get("max") is not None
            gte_col = params.get("gte_column")
            lte_col = params.get("lte_column")
            ratio_col = params.get("max_ratio_column")
            if not (has_min or has_max or gte_col or lte_col or ratio_col):
                raise _config_error(
                    "value_range 规则至少需要 min / max / gte_column / lte_column / max_ratio_column 之一"
                )
            for key in ("min", "max"):
                if params.get(key) is not None:
                    v = params[key]
                    if isinstance(v, (int, float)) and not isinstance(v, bool):
                        if not math.isfinite(float(v)):
                            raise _config_error(f"params.{key} 必须是有限数字")
                    elif isinstance(v, str):
                        # 支持 ISO 日期/日期时间字符串（时间列比较）
                        s = v.strip()
                        try:
                            if len(s) == 10:
                                date.fromisoformat(s)
                            else:
                                from datetime import datetime

                                datetime.fromisoformat(s)
                        except ValueError as exc:
                            raise _config_error(
                                f"params.{key} 不是合法数字或 ISO 时间（YYYY-MM-DD[THH:MM:SS]）"
                            ) from exc
                    else:
                        raise _config_error(f"params.{key} 必须是数字或 ISO 时间字符串")
            if (
                has_min
                and has_max
                and isinstance(params["min"], (int, float))
                and isinstance(params["max"], (int, float))
                and float(params["min"]) > float(params["max"])
            ):
                raise _config_error("params.min 不能大于 params.max")
            for key in ("gte_column", "lte_column", "max_ratio_column"):
                ref = params.get(key)
                if ref is None:
                    continue
                if not isinstance(ref, str) or not ref.strip():
                    raise _config_error(f"params.{key} 必须是列名（非空字符串）")
                if ref not in cols:
                    raise _config_error(f"params.{key} 引用的列不存在：{table}.{ref}")
            if ratio_col:
                ratio = params.get("max_ratio", 1)
                if not _is_real_number(ratio) or float(ratio) <= 0:
                    raise _config_error("params.max_ratio 必须是大于 0 的数字")

        elif rule_type == "freshness":
            _require_column(rule | {"column": column}, "freshness 规则必须指定 column")
            ref_date = params.get("reference_date")
            if ref_date is not None:
                if not isinstance(ref_date, str):
                    raise _config_error("params.reference_date 必须是 YYYY-MM-DD 字符串")
                try:
                    date.fromisoformat(ref_date)
                except ValueError as exc:
                    raise _config_error("params.reference_date 格式应为 YYYY-MM-DD") from exc

        elif rule_type == "row_volume":
            _require_column(rule | {"column": column}, "row_volume 规则必须指定 column（时间列）")
            bm = params.get("baseline_months", 3)
            if isinstance(bm, bool) or not isinstance(bm, (int, float)) or float(bm) != int(bm):
                raise _config_error("params.baseline_months 必须是正整数")
            if int(bm) < 1 or int(bm) > 60:
                raise _config_error("params.baseline_months 取值范围为 1~60")

        elif rule_type == "cross_table_consistency":
            mode = params.get("mode")
            if mode not in ("orphan", "summary"):
                raise _config_error(
                    "cross_table_consistency 规则需要 params.mode 为 orphan 或 summary"
                )
            if mode == "orphan":
                _require_column(
                    rule | {"column": column}, "cross_table_consistency(orphan) 规则必须指定 column（子表外键列）"
                )
                parent_table = params.get("parent_table")
                parent_col = params.get("parent_column")
                if not isinstance(parent_table, str) or not parent_table.strip():
                    raise _config_error("orphan 模式需要 params.parent_table（父表名）")
                if not isinstance(parent_col, str) or not parent_col.strip():
                    raise _config_error("orphan 模式需要 params.parent_column（父表列名）")
                parent_table = parent_table.strip()
                parent_col = parent_col.strip()
                if parent_table not in existing:
                    raise _config_error(f"父表不存在：{parent_table}")
                parent_cols = _table_columns(con, parent_table)
                if parent_col not in parent_cols:
                    raise _config_error(f"父表列不存在：{parent_table}.{parent_col}")
            else:  # summary
                child_table = params.get("child_table")
                join_key = params.get("join_key")
                time_col = params.get("time_column")
                if not isinstance(child_table, str) or not child_table.strip():
                    raise _config_error("summary 模式需要 params.child_table（子表名）")
                child_table = child_table.strip()
                if child_table not in existing:
                    raise _config_error(f"子表不存在：{child_table}")
                if not isinstance(join_key, str) or not join_key.strip():
                    raise _config_error("summary 模式需要 params.join_key（关联键列名）")
                join_key = join_key.strip()
                child_cols = _table_columns(con, child_table)
                if join_key not in cols or join_key not in child_cols:
                    raise _config_error(
                        f"join_key 列必须同时存在于 {table} 与 {child_table}：{join_key}"
                    )
                if not isinstance(time_col, str) or not time_col.strip():
                    raise _config_error("summary 模式需要 params.time_column（父表时间列名）")
                time_col = time_col.strip()
                if time_col not in cols:
                    raise _config_error(f"time_column 列不存在：{table}.{time_col}")
                granularity = params.get("granularity", "month")
                if granularity != "month":
                    raise _config_error("cross_table_consistency(summary) 仅支持 granularity=month")
                for fkey in ("parent_filter", "child_filter"):
                    fval = params.get(fkey)
                    if fval is None:
                        continue
                    if not isinstance(fval, str):
                        raise _config_error(f"params.{fkey} 必须是字符串（SQL 布尔表达式）")
                    if len(fval) > 1000:
                        raise _config_error(f"params.{fkey} 过长（上限 1000 字符）")
                    if any(tok in fval for tok in (";", "--", "/*", "*/")):
                        raise _config_error(
                            f"params.{fkey} 不允许包含分号或 SQL 注释（仅接受布尔过滤表达式）"
                        )

        elif rule_type == "diff_consistency":
            _validate_diff_params(params, existing)

    finally:
        con.close()

    return {
        "name": name,
        "table": table,
        "column": column,
        "rule_type": rule_type,
        "threshold": num_out(threshold),
        "params": params,
        "severity": severity,
        "description": str(rule.get("description") or ""),
    }


def _validate_diff_params(params: dict[str, Any], existing: set[str]) -> None:
    side_a = params.get("side_a")
    side_b = params.get("side_b")
    if not isinstance(side_a, dict):
        raise _config_error("diff_consistency 规则缺少 params.side_a 对象（DiffRequest.side_a）")
    if not isinstance(side_b, dict):
        raise _config_error("diff_consistency 规则缺少 params.side_b 对象（DiffRequest.side_b）")
    _validate_diff_side(side_a, "side_a", existing)
    _validate_diff_side(side_b, "side_b", existing)

    keys = params.get("keys")
    if not isinstance(keys, list) or not keys:
        raise _config_error("diff_consistency 规则缺少 params.keys（非空字符串数组）")
    for k in keys:
        if not isinstance(k, str) or not k.strip():
            raise _config_error("params.keys 元素必须是非空字符串")

    compare_columns = params.get("compare_columns")
    if compare_columns is not None:
        if not isinstance(compare_columns, list) or not all(
            isinstance(c, str) and c.strip() for c in compare_columns
        ):
            raise _config_error("params.compare_columns 必须是字符串数组")

    aggregations = params.get("aggregations")
    if aggregations is not None:
        if not isinstance(aggregations, list):
            raise _config_error("params.aggregations 必须是数组")
        for item in aggregations:
            if not isinstance(item, dict):
                raise _config_error("params.aggregations 每项必须是对象")
            if not isinstance(item.get("name"), str) or not item["name"].strip():
                raise _config_error("params.aggregations[].name 必须是非空字符串")
            dims = item.get("dimensions", [])
            if not isinstance(dims, list) or not all(isinstance(d, str) for d in dims):
                raise _config_error("params.aggregations[].dimensions 必须是字符串数组")
            if not isinstance(item.get("measure"), str) or not item["measure"].strip():
                raise _config_error("params.aggregations[].measure 必须是非空字符串")
            if item.get("agg") not in ("sum", "count", "avg", "min", "max"):
                raise _config_error("params.aggregations[].agg 只能是 sum/count/avg/min/max")

    tolerance = params.get("tolerance")
    if tolerance is not None:
        if not isinstance(tolerance, dict):
            raise _config_error("params.tolerance 必须是对象 {abs, rel}")
        for key in ("abs", "rel"):
            if key in tolerance and tolerance[key] is not None:
                if not _is_real_number(tolerance[key]) or float(tolerance[key]) < 0:
                    raise _config_error(f"params.tolerance.{key} 必须是非负数字")

    sample_limit = params.get("sample_limit")
    if sample_limit is not None:
        if (
            isinstance(sample_limit, bool)
            or not isinstance(sample_limit, int)
            or not (1 <= sample_limit <= 500)
        ):
            raise _config_error("params.sample_limit 必须是 1~500 的整数")


def _validate_diff_side(side: dict[str, Any], name: str, existing: set[str]) -> None:
    typ = side.get("type")
    if typ == "sql":
        if not isinstance(side.get("sql"), str) or not side["sql"].strip():
            raise _config_error(f"{name}.sql 不能为空（type=sql）")
    elif typ == "table":
        tbl = side.get("table")
        if not isinstance(tbl, str) or not tbl.strip():
            raise _config_error(f"{name}.table 不能为空（type=table）")
        if tbl.strip() not in existing:
            raise _config_error(f"{name} 引用的表不存在：{tbl}")
    elif typ == "qa":
        qa_id = side.get("qa_id")
        if isinstance(qa_id, bool) or not isinstance(qa_id, int) or qa_id <= 0:
            raise _config_error(f"{name}.qa_id 必须是正整数（type=qa）")
    elif typ == "dataset":
        ds = side.get("dataset_id")
        if not isinstance(ds, str) or not ds.strip():
            raise _config_error(f"{name}.dataset_id 不能为空（type=dataset）")
    elif typ == "inline":
        cols = side.get("columns")
        rows = side.get("rows")
        if not isinstance(cols, list) or not cols or not all(isinstance(c, str) for c in cols):
            raise _config_error(f"{name}.columns 必须是非空字符串数组（type=inline）")
        if not isinstance(rows, list):
            raise _config_error(f"{name}.rows 必须是二维数组（type=inline）")
        for row in rows:
            if not isinstance(row, list) or len(row) != len(cols):
                raise _config_error(f"{name}.rows 每行长度必须与 columns 一致（{len(cols)} 列）")
    else:
        raise _config_error(f"{name}.type 必须是 sql/table/qa/dataset/inline 之一")


# ---------------------------------------------------------------------------
# 规则 CRUD
# ---------------------------------------------------------------------------


def list_rules(
    table: str | None = None,
    rule_type: str | None = None,
    enabled: bool | None = None,
) -> dict[str, Any]:
    ensure_seed_rules()
    clauses: list[str] = []
    args: list[Any] = []
    if table is not None:
        clauses.append("table_name = ?")
        args.append(table)
    if rule_type is not None:
        clauses.append("rule_type = ?")
        args.append(rule_type)
    if enabled is not None:
        clauses.append("enabled = ?")
        args.append(1 if enabled else 0)
    sql = "SELECT * FROM health_rules"
    if clauses:
        sql += " WHERE " + " AND ".join(clauses)
    sql += " ORDER BY id ASC"
    with storage.meta_conn() as con:
        rows = con.execute(sql, args).fetchall()
    items = [_rule_from_row(r) for r in rows]
    return {"items": items, "total": len(items)}


def get_rule(rule_id: str) -> dict[str, Any] | None:
    ensure_seed_rules()
    with storage.meta_conn() as con:
        row = con.execute("SELECT * FROM health_rules WHERE id = ?", [rule_id]).fetchone()
    return _rule_from_row(row) if row is not None else None


def create_rule(payload: dict[str, Any]) -> dict[str, Any]:
    ensure_seed_rules()
    data = dict(payload)
    raw_id = data.get("id")
    if raw_id is not None and str(raw_id).strip() != "":
        rule_id = str(raw_id).strip()
        if not RULE_ID_PATTERN.match(rule_id):
            raise _config_error(
                f"规则 ID 格式非法：{rule_id}（需匹配 ^[a-z][a-z0-9_]{{2,63}}$）"
            )
    else:
        rule_id = ""

    validated = validate_rule_config(data)
    enabled = data.get("enabled")
    enabled_int = 1 if (True if enabled is None else bool(enabled)) else 0

    now = storage.now_iso()
    with storage.meta_conn() as con:
        if not rule_id:
            for _ in range(20):
                candidate = RULE_ID_AUTO_PREFIX + uuid.uuid4().hex[:8]
                exists = con.execute(
                    "SELECT 1 FROM health_rules WHERE id = ?", [candidate]
                ).fetchone()
                if exists is None:
                    rule_id = candidate
                    break
            if not rule_id:
                raise _api_error("INTERNAL_ERROR", "生成规则 ID 失败，请重试", 500)
        else:
            exists = con.execute(
                "SELECT 1 FROM health_rules WHERE id = ?", [rule_id]
            ).fetchone()
            if exists is not None:
                raise _api_error("RULE_ID_EXISTS", f"规则 ID 已存在：{rule_id}", 409)
        try:
            con.execute(
                "INSERT INTO health_rules "
                "(id, name, table_name, column_name, rule_type, threshold, params_json, severity, "
                " enabled, is_default, description, created_at, updated_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 0, ?, ?, ?)",
                (
                    rule_id,
                    validated["name"],
                    validated["table"],
                    validated["column"],
                    validated["rule_type"],
                    float(validated["threshold"]),
                    json.dumps(validated["params"], ensure_ascii=False),
                    validated["severity"],
                    enabled_int,
                    validated["description"],
                    now,
                    now,
                ),
            )
        except sqlite3.IntegrityError as exc:
            raise _api_error("RULE_ID_EXISTS", f"规则 ID 已存在：{rule_id}", 409) from exc
        row = con.execute("SELECT * FROM health_rules WHERE id = ?", [rule_id]).fetchone()
    return _rule_from_row(row)


def update_rule(rule_id: str, patch: dict[str, Any]) -> dict[str, Any]:
    ensure_seed_rules()
    with storage.meta_conn() as con:
        row = con.execute("SELECT * FROM health_rules WHERE id = ?", [rule_id]).fetchone()
        if row is None:
            raise _api_error("RULE_NOT_FOUND", f"体检规则不存在：{rule_id}", 404)
        current = _rule_from_row(row)
        merged = {
            "name": current["name"],
            "table": current["table"],  # 不可改
            "column": current["column"],
            "rule_type": current["rule_type"],  # 不可改
            "threshold": current["threshold"],
            "params": current["params"],
            "severity": current["severity"],
            "enabled": current["enabled"],
            "description": current["description"],
        }
        if "name" in patch:
            if patch["name"] is None:
                raise _config_error("规则名称 name 不能为空")
            merged["name"] = patch["name"]
        if "column" in patch:
            merged["column"] = patch["column"]
        if "threshold" in patch:
            merged["threshold"] = patch["threshold"]  # None -> 使用规则类型默认值
        if "params" in patch:
            merged["params"] = {} if patch["params"] is None else patch["params"]
        if "severity" in patch and patch["severity"] is not None:
            merged["severity"] = patch["severity"]
        if "enabled" in patch and patch["enabled"] is not None:
            merged["enabled"] = bool(patch["enabled"])
        if "description" in patch:
            merged["description"] = "" if patch["description"] is None else patch["description"]

        validated = validate_rule_config(merged)
        enabled_int = 1 if merged["enabled"] else 0
        now = storage.now_iso()
        con.execute(
            "UPDATE health_rules SET name = ?, column_name = ?, threshold = ?, params_json = ?, "
            "severity = ?, enabled = ?, description = ?, updated_at = ? WHERE id = ?",
            (
                validated["name"],
                validated["column"],
                float(validated["threshold"]),
                json.dumps(validated["params"], ensure_ascii=False),
                validated["severity"],
                enabled_int,
                validated["description"],
                now,
                rule_id,
            ),
        )
        row = con.execute("SELECT * FROM health_rules WHERE id = ?", [rule_id]).fetchone()
    return _rule_from_row(row)


def delete_rule(rule_id: str) -> dict[str, Any]:
    ensure_seed_rules()
    with storage.meta_conn() as con:
        cur = con.execute("DELETE FROM health_rules WHERE id = ?", [rule_id])
        if cur.rowcount == 0:
            raise _api_error("RULE_NOT_FOUND", f"体检规则不存在：{rule_id}", 404)
    return {"deleted": True, "id": rule_id}


# ---------------------------------------------------------------------------
# 问题描述 / 建议
# ---------------------------------------------------------------------------


def _pct(value: Any) -> str:
    try:
        return f"{float(value) * 100:.2f}%"
    except Exception:  # noqa: BLE001
        return str(value)


def _describe_issue(rule: dict[str, Any], ev: dict[str, Any]) -> str:
    rt = rule["rule_type"]
    table = rule["table"]
    column = rule.get("column")
    thr = ev.get("threshold")
    try:
        if rt == "null_rate":
            return (
                f"{table}.{column} 空值率 {_pct(ev.get('null_rate'))}"
                f"（{ev.get('null_rows')}/{ev.get('total_rows')} 行）"
                f"，超过阈值 {_pct(thr)}"
            )
        if rt == "uniqueness":
            keys = ev.get("key_columns") or ([column] if column else [])
            key_label = f"{table}.{keys[0]}" if len(keys) == 1 else f"{table} ({', '.join(keys)})"
            return (
                f"{key_label} 存在 {ev.get('duplicate_key_groups')} 组重复键"
                f"（多出 {ev.get('duplicate_extra_rows')} 行），超过阈值 {thr}"
            )
        if rt == "enum_domain":
            bad_vals = ev.get("invalid_values") or []
            sample = "、".join(f"「{v.get('value')}」×{v.get('count')}" for v in bad_vals[:3])
            suffix = f"：{sample}" if sample else ""
            return (
                f"{table}.{column} 存在 {ev.get('invalid_rows')} 行未登记枚举值{suffix}"
                f"（占 {_pct(ev.get('invalid_rate'))}），超过阈值 {thr}"
            )
        if rt == "value_range":
            conds = json.dumps(ev.get("conditions") or {}, ensure_ascii=False)
            return (
                f"{table}.{column} 存在 {ev.get('violating_rows')} 行取值异常"
                f"（违反条件 {conds}，占 {_pct(ev.get('violating_rate'))}），超过阈值 {thr}"
            )
        if rt == "freshness":
            if ev.get("max_time") is None:
                return (
                    f"{table}.{column} 无任何有效时间（全为 NULL），视为长期停滞，"
                    f"超过阈值 {ev.get('threshold_days')} 天"
                )
            return (
                f"{table}.{column} 最新时间为 {ev.get('max_time')}，"
                f"距基准日 {ev.get('reference_date')} 已停滞 {ev.get('stale_days')} 天，"
                f"超过阈值 {ev.get('threshold_days')} 天"
            )
        if rt == "row_volume":
            anomalies = ev.get("anomalies") or []
            if anomalies:
                a = anomalies[0]
                try:
                    dev_txt = f"{float(a.get('deviation')) * 100:.2f}%"
                except Exception:  # noqa: BLE001
                    dev_txt = str(a.get("deviation"))
                return (
                    f"{table}.{column} 有 {len(anomalies)} 个月行数波动超过阈值 {thr}"
                    f"（如 {a.get('month')} 为 {a.get('count')} 行，较基线 {a.get('baseline')} 偏差 {dev_txt}）"
                )
            return f"{table}.{column} 月度行数波动超过阈值 {thr}"
        if rt == "cross_table_consistency":
            if ev.get("mode") == "orphan":
                return (
                    f"{table}.{column} 存在 {ev.get('orphan_rows')} 行孤儿记录"
                    f"（父表 {ev.get('parent_table')}.{ev.get('parent_column')} 中不存在对应值，"
                    f"占 {_pct(ev.get('orphan_rate'))}），超过阈值 {thr}"
                )
            periods = ev.get("mismatched_periods") or []
            extra = ""
            if periods:
                p = periods[0]
                extra = (
                    f"；如 {p.get('period')} 左 {p.get('left_count')} 右 {p.get('right_count')}，"
                    f"差 {p.get('diff')}"
                )
            return (
                f"{table} 与 {ev.get('child_table')} 按 {ev.get('time_column')} 月度汇总不一致 "
                f"{len(periods)} 个月（合计差值 {ev.get('total_abs_diff')}），超过阈值 {thr}{extra}"
            )
        if rt == "diff_consistency":
            return (
                f"对拍结果 {ev.get('status')}，差异总量 {ev.get('total_diff')}"
                f"（仅 A 有 {ev.get('only_in_a_count')}、仅 B 有 {ev.get('only_in_b_count')}、"
                f"字段差异 {ev.get('field_diff_rows')}、聚合差异 {ev.get('aggregation_diff_count')}），"
                f"超过阈值 {thr}"
            )
    except Exception:  # noqa: BLE001
        pass
    return f"{table}.{column or ''} 触发规则 {rule.get('name') or rule['rule_type']}"


def _suggestion_for(rule: dict[str, Any], ev: dict[str, Any]) -> str:
    rt = rule["rule_type"]
    if rt == "cross_table_consistency" and ev.get("mode") == "orphan":
        return ORPHAN_SUGGESTION
    return SUGGESTIONS.get(rt, "请核查该数据质量问题并按业务规则修复。")


# ---------------------------------------------------------------------------
# 执行体检
# ---------------------------------------------------------------------------


def run_health_check(
    rule_ids: list[str] | None = None,
    tables: list[str] | None = None,
) -> dict[str, Any]:
    ensure_seed_rules()
    with storage.meta_conn() as con:
        if rule_ids is not None:
            ids = [str(i) for i in rule_ids]
            if not ids:
                rows = []
            else:
                placeholders = ", ".join("?" for _ in ids)
                rows = con.execute(
                    f"SELECT * FROM health_rules WHERE id IN ({placeholders}) ORDER BY id ASC",
                    ids,
                ).fetchall()
        else:
            rows = con.execute(
                "SELECT * FROM health_rules WHERE enabled = 1 ORDER BY id ASC"
            ).fetchall()

    rules = [_rule_from_row(r) for r in rows]
    if tables is not None:
        table_set = {str(t) for t in tables}
        rules = [r for r in rules if r["table"] in table_set]
    if not rules:
        raise _api_error(
            "NO_RULES_MATCH",
            "没有匹配的体检规则（请检查 rule_ids / tables 筛选或规则启用状态）",
            400,
        )

    started_at = storage.now_iso()
    t0 = time.perf_counter()
    reference_date = date.today()
    issues_built: list[dict[str, Any]] = []
    rule_errors: list[dict[str, Any]] = []

    con = _open_demo_read()
    try:
        for rule in rules:
            try:
                result = evaluate_rule(con, rule, reference_date)
            except RuleExecutionError as exc:
                rule_errors.append(
                    {
                        "rule_id": rule["id"],
                        "rule_type": rule["rule_type"],
                        "table": rule["table"],
                        "message": exc.message,
                    }
                )
                continue
            except Exception as exc:  # noqa: BLE001 - 单条规则失败不影响其他规则
                rule_errors.append(
                    {
                        "rule_id": rule["id"],
                        "rule_type": rule["rule_type"],
                        "table": rule["table"],
                        "message": f"规则执行失败：{exc.__class__.__name__}: {exc}",
                    }
                )
                continue
            if result["triggered"]:
                ev = to_jsonable(result["evidence"])
                issues_built.append(
                    {
                        "rule_id": rule["id"],
                        "rule_type": rule["rule_type"],
                        "table": rule["table"],
                        "column": rule["column"],
                        "severity": rule["severity"],
                        "title": rule["name"],
                        "description": _describe_issue(rule, ev),
                        "evidence_json": ev,
                        "suggestion": _suggestion_for(rule, ev),
                        "status": "open",
                    }
                )
    finally:
        try:
            con.close()
        except Exception:  # noqa: BLE001
            pass

    finished_at = storage.now_iso()
    duration_ms = max(0, int(round((time.perf_counter() - t0) * 1000)))

    issues_by_severity: dict[str, int] = {}
    for sev in SEVERITIES:
        c = sum(1 for it in issues_built if it["severity"] == sev)
        if c:
            issues_by_severity[sev] = c
    issues_by_rule_type: dict[str, int] = {}
    for rt in RULE_TYPES:
        c = sum(1 for it in issues_built if it["rule_type"] == rt)
        if c:
            issues_by_rule_type[rt] = c

    rules_total = len(rules)
    issues_total = len(issues_built)
    rules_passed = max(0, rules_total - issues_total - len(rule_errors))
    error_message = (
        json.dumps({"rule_errors": rule_errors}, ensure_ascii=False) if rule_errors else None
    )

    with storage.meta_conn() as con:
        cur = con.execute(
            "INSERT INTO health_runs "
            "(status, rules_total, rules_passed, issues_total, issues_by_severity_json, "
            " issues_by_rule_type_json, duration_ms, error_message, started_at, finished_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                "completed",
                rules_total,
                rules_passed,
                issues_total,
                json.dumps(issues_by_severity, ensure_ascii=False),
                json.dumps(issues_by_rule_type, ensure_ascii=False),
                duration_ms,
                error_message,
                started_at,
                finished_at,
            ),
        )
        run_id = int(cur.lastrowid)
        created_at = storage.now_iso()
        issues: list[dict[str, Any]] = []
        for it in issues_built:
            icur = con.execute(
                "INSERT INTO health_issues "
                "(run_id, rule_id, rule_type, table_name, column_name, severity, title, description, "
                " evidence_json, suggestion, status, created_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    run_id,
                    it["rule_id"],
                    it["rule_type"],
                    it["table"],
                    it["column"],
                    it["severity"],
                    it["title"],
                    it["description"],
                    json.dumps(it["evidence_json"], ensure_ascii=False),
                    it["suggestion"],
                    it["status"],
                    created_at,
                ),
            )
            issues.append(
                {
                    "id": int(icur.lastrowid),
                    "run_id": run_id,
                    "rule_id": it["rule_id"],
                    "rule_type": it["rule_type"],
                    "table": it["table"],
                    "column": it["column"],
                    "severity": it["severity"],
                    "title": it["title"],
                    "description": it["description"],
                    "evidence_json": it["evidence_json"],
                    "suggestion": it["suggestion"],
                    "status": it["status"],
                    "created_at": created_at,
                }
            )

    report: dict[str, Any] = {
        "id": run_id,
        "run_id": run_id,
        "status": "completed",
        "started_at": started_at,
        "finished_at": finished_at,
        "duration_ms": duration_ms,
        "rules_total": rules_total,
        "rules_passed": rules_passed,
        "issues_total": issues_total,
        "issues_by_severity": issues_by_severity,
        "issues_by_rule_type": issues_by_rule_type,
        "issues": issues,
    }
    if rule_errors:
        report["rule_errors"] = rule_errors
    return report


# ---------------------------------------------------------------------------
# 运行历史 / 报告 / 问题状态
# ---------------------------------------------------------------------------


def _run_summary_from_row(row: sqlite3.Row) -> dict[str, Any]:
    by_sev = _json_or(row["issues_by_severity_json"], {})
    by_type = _json_or(row["issues_by_rule_type_json"], {})
    return {
        "id": row["id"],
        "status": row["status"],
        "started_at": row["started_at"],
        "finished_at": row["finished_at"],
        "duration_ms": row["duration_ms"],
        "rules_total": row["rules_total"],
        "rules_passed": row["rules_passed"],
        "issues_total": row["issues_total"],
        "issues_by_severity": by_sev if isinstance(by_sev, dict) else {},
        "issues_by_rule_type": by_type if isinstance(by_type, dict) else {},
    }


def list_runs(limit: int = 20, offset: int = 0) -> dict[str, Any]:
    with storage.meta_conn() as con:
        total = int(con.execute("SELECT COUNT(*) FROM health_runs").fetchone()[0] or 0)
        rows = con.execute(
            "SELECT id, status, started_at, finished_at, duration_ms, rules_total, rules_passed, "
            "issues_total, issues_by_severity_json, issues_by_rule_type_json "
            "FROM health_runs ORDER BY id DESC LIMIT ? OFFSET ?",
            [int(limit), int(offset)],
        ).fetchall()
    return {"items": [_run_summary_from_row(r) for r in rows], "total": total}


def get_report(run_id: int) -> dict[str, Any]:
    with storage.meta_conn() as con:
        run_row = con.execute("SELECT * FROM health_runs WHERE id = ?", [int(run_id)]).fetchone()
        if run_row is None:
            raise _api_error("RUN_NOT_FOUND", f"体检运行记录不存在：{run_id}", 404)
        issue_rows = con.execute(
            "SELECT * FROM health_issues WHERE run_id = ? ORDER BY id ASC", [int(run_id)]
        ).fetchall()

    report: dict[str, Any] = {
        "id": run_row["id"],
        "run_id": run_row["id"],
        "status": run_row["status"],
        "started_at": run_row["started_at"],
        "finished_at": run_row["finished_at"],
        "duration_ms": run_row["duration_ms"],
        "rules_total": run_row["rules_total"],
        "rules_passed": run_row["rules_passed"],
        "issues_total": run_row["issues_total"],
        "issues_by_severity": _json_or(run_row["issues_by_severity_json"], {}) or {},
        "issues_by_rule_type": _json_or(run_row["issues_by_rule_type_json"], {}) or {},
        "issues": [_issue_from_row(r) for r in issue_rows],
    }
    err = run_row["error_message"]
    if err:
        parsed = _json_or(err, None)
        if isinstance(parsed, dict) and "rule_errors" in parsed:
            report["rule_errors"] = parsed.get("rule_errors") or []
        else:
            report["error_message"] = err
    return report


def update_issue(issue_id: int, status: str) -> dict[str, Any]:
    if status not in ISSUE_STATUSES:
        raise _api_error(
            "VALIDATION_ERROR",
            f"status 只能是 {' / '.join(ISSUE_STATUSES)}",
            422,
        )
    with storage.meta_conn() as con:
        row = con.execute("SELECT * FROM health_issues WHERE id = ?", [int(issue_id)]).fetchone()
        if row is None:
            raise _api_error("ISSUE_NOT_FOUND", f"体检问题不存在：{issue_id}", 404)
        con.execute("UPDATE health_issues SET status = ? WHERE id = ?", [status, int(issue_id)])
        row = con.execute("SELECT * FROM health_issues WHERE id = ?", [int(issue_id)]).fetchone()
    return _issue_from_row(row)


# ---------------------------------------------------------------------------
# 导出（HTML / JSON）
# ---------------------------------------------------------------------------

_EXPORT_CSS = """
*{box-sizing:border-box}
body{margin:0;padding:24px;background:#f5f7fa;color:#1f2937;font-family:"Microsoft YaHei","PingFang SC","Helvetica Neue",Arial,sans-serif;font-size:14px;line-height:1.6}
.wrap{max-width:1180px;margin:0 auto}
h1{font-size:22px;margin:0 0 4px}
h2{font-size:16px;margin:24px 0 10px;padding-left:8px;border-left:4px solid #409eff}
.sub{color:#6b7280;font-size:12px;margin-bottom:16px}
.cards{display:flex;flex-wrap:wrap;gap:12px;margin:12px 0 4px}
.card{background:#fff;border:1px solid #e5e7eb;border-radius:6px;padding:10px 16px;min-width:120px}
.card .k{color:#6b7280;font-size:12px}
.card .v{font-size:20px;font-weight:600;margin-top:2px}
.meta{background:#fff;border:1px solid #e5e7eb;border-radius:6px;padding:12px 16px;margin-top:12px}
.meta span{display:inline-block;margin-right:24px;color:#374151}
table{width:100%;border-collapse:collapse;background:#fff;border:1px solid #e5e7eb;border-radius:6px;overflow:hidden;font-size:13px}
th,td{border:1px solid #e5e7eb;padding:8px 10px;text-align:left;vertical-align:top}
th{background:#f3f4f6;font-weight:600;white-space:nowrap}
.tag{display:inline-block;padding:1px 8px;border-radius:10px;font-size:12px;white-space:nowrap}
.high{background:#fef0f0;color:#f56c6c}
.medium{background:#fdf6ec;color:#e6a23c}
.low{background:#f0f9eb;color:#67c23a}
.st-open{background:#ecf5ff;color:#409eff}
.st-ignored{background:#f4f4f5;color:#909399}
.st-resolved{background:#f0f9eb;color:#67c23a}
pre{background:#f8fafc;border:1px solid #e5e7eb;border-radius:4px;padding:8px;margin:0;white-space:pre-wrap;word-break:break-word;font-size:12px;max-height:340px;overflow:auto}
.muted{color:#6b7280}
.footer{margin-top:24px;color:#9ca3af;font-size:12px}
.empty{background:#fff;border:1px solid #e5e7eb;border-radius:6px;padding:24px;text-align:center;color:#6b7280}
""".strip()


def _esc(v: Any) -> str:
    return html.escape("" if v is None else str(v), quote=True)


def _sev_tag(sev: str) -> str:
    cls = sev if sev in ("high", "medium", "low") else "low"
    return f'<span class="tag {cls}">{_esc(SEVERITY_LABELS.get(sev, sev))}（{_esc(sev)}）</span>'


def _status_tag(status: str) -> str:
    cls = f"st-{status}" if status in ISSUE_STATUSES else "st-open"
    return f'<span class="tag {cls}">{_esc(ISSUE_STATUS_LABELS.get(status, status))}</span>'


def build_html_report(report: dict[str, Any]) -> str:
    run_id = report.get("run_id", report.get("id"))
    by_sev = report.get("issues_by_severity") or {}
    by_type = report.get("issues_by_rule_type") or {}
    issues = report.get("issues") or []

    sev_text = "，".join(
        f"{SEVERITY_LABELS.get(k, k)} {v}" for k, v in by_sev.items()
    ) or "无"
    type_text = "，".join(
        f"{RULE_TYPE_LABELS.get(k, k)} {v}" for k, v in by_type.items()
    ) or "无"

    parts: list[str] = []
    parts.append('<!DOCTYPE html><html lang="zh-CN"><head><meta charset="utf-8">')
    parts.append(f"<title>数据体检报告 #{_esc(run_id)}</title>")
    parts.append(f"<style>{_EXPORT_CSS}</style></head><body><div class=\"wrap\">")
    parts.append("<h1>数据体检报告</h1>")
    parts.append(
        '<div class="sub">AI 数据分析系统 · 确定性规则引擎体检结果（演示数据为政务合成数据）</div>'
    )

    cards = [
        ("规则总数", report.get("rules_total")),
        ("通过规则", report.get("rules_passed")),
        ("问题总数", report.get("issues_total")),
        ("耗时(ms)", report.get("duration_ms")),
    ]
    parts.append('<div class="cards">')
    for k, v in cards:
        parts.append(f'<div class="card"><div class="k">{_esc(k)}</div><div class="v">{_esc(v)}</div></div>')
    parts.append("</div>")

    parts.append('<div class="meta">')
    parts.append(f'<span><b>报告编号：</b>#{_esc(run_id)}</span>')
    parts.append(f'<span><b>状态：</b>{_esc(report.get("status"))}</span>')
    parts.append(f'<span><b>开始时间：</b>{_esc(report.get("started_at"))}</span>')
    parts.append(f'<span><b>结束时间：</b>{_esc(report.get("finished_at"))}</span>')
    parts.append(f'<span><b>严重级别分布：</b>{_esc(sev_text)}</span>')
    parts.append(f'<span><b>规则类型分布：</b>{_esc(type_text)}</span>')
    parts.append("</div>")

    rule_errors = report.get("rule_errors") or []
    if rule_errors:
        parts.append("<h2>规则执行失败说明</h2>")
        parts.append("<table><thead><tr><th>规则 ID</th><th>类型</th><th>表</th><th>说明</th></tr></thead><tbody>")
        for e in rule_errors:
            parts.append(
                f"<tr><td>{_esc(e.get('rule_id'))}</td><td>{_esc(e.get('rule_type'))}</td>"
                f"<td>{_esc(e.get('table'))}</td><td>{_esc(e.get('message'))}</td></tr>"
            )
        parts.append("</tbody></table>")

    parts.append("<h2>问题清单</h2>")
    if not issues:
        parts.append('<div class="empty">本次体检未发现问题，全部规则通过。</div>')
    else:
        parts.append(
            "<table><thead><tr>"
            "<th>#</th><th>级别</th><th>规则类型</th><th>表 / 列</th><th>问题描述</th>"
            "<th>证据（evidence_json）</th><th>修复建议</th><th>状态</th>"
            "</tr></thead><tbody>"
        )
        for idx, issue in enumerate(issues, start=1):
            rt = issue.get("rule_type", "")
            table_col = issue.get("table") or ""
            if issue.get("column"):
                table_col = f"{table_col}.{issue['column']}"
            ev = issue.get("evidence_json") or {}
            ev_text = json.dumps(ev, ensure_ascii=False, indent=2)
            parts.append("<tr>")
            parts.append(f"<td>{idx}</td>")
            parts.append(f"<td>{_sev_tag(issue.get('severity', ''))}</td>")
            parts.append(f"<td>{_esc(RULE_TYPE_LABELS.get(rt, rt))}<br><span class=\"muted\">{_esc(rt)}</span></td>")
            parts.append(f"<td>{_esc(table_col)}<br><span class=\"muted\">{_esc(issue.get('rule_id'))}</span></td>")
            parts.append(
                f"<td><b>{_esc(issue.get('title'))}</b><br>{_esc(issue.get('description'))}</td>"
            )
            parts.append(f"<td><pre>{_esc(ev_text)}</pre></td>")
            parts.append(f"<td>{_esc(issue.get('suggestion'))}</td>")
            parts.append(f"<td>{_status_tag(issue.get('status', 'open'))}</td>")
            parts.append("</tr>")
        parts.append("</tbody></table>")

    parts.append(
        '<div class="footer">本报告由 AI 数据分析系统自动生成；演示库数据全部为程序合成的虚构政务数据。'
        "证据计数来自 DuckDB 内聚合执行结果，样本字段仅作展示。</div>"
    )
    parts.append("</div></body></html>")
    return "".join(parts)


def export_report(run_id: int, fmt: str) -> tuple[str, str, str]:
    """返回 ``(content, media_type, filename)``；非法 format 抛 400 INVALID_FORMAT。"""
    fmt_norm = (fmt or "html").lower()
    if fmt_norm not in ("html", "json"):
        raise _api_error("INVALID_FORMAT", f"导出格式非法：{fmt}（仅支持 html 或 json）", 400)
    report = get_report(run_id)
    if fmt_norm == "json":
        content = json.dumps(report, ensure_ascii=False, indent=2)
        return content, "application/json; charset=utf-8", f"health_report_{run_id}.json"
    content = build_html_report(report)
    return content, "text/html; charset=utf-8", f"health_report_{run_id}.html"
