"""体检规则求值引擎（B1）。

- 8 类确定性规则，全部在 DuckDB 内聚合（不拉全量数据）
- 语义与 ``scripts/gen_demo_data.py:eval_rule`` 保持一致（同一份数据应得到相同触发结果与计数）
- ``diff_consistency`` 懒导入对拍引擎（B4 的 ``app.diff.engine.run_diff``），缺失时抛 RuleExecutionError
"""
from __future__ import annotations

import math
from datetime import date, datetime, time as dt_time
from decimal import Decimal
from typing import Any

# 8 类规则枚举（与 SQLite CHECK 约束一致）
RULE_TYPES: tuple[str, ...] = (
    "null_rate",
    "uniqueness",
    "enum_domain",
    "value_range",
    "freshness",
    "row_volume",
    "cross_table_consistency",
    "diff_consistency",
)

# 未传 threshold 时的默认值（CONTRACT §6.1）
DEFAULT_THRESHOLDS: dict[str, float] = {
    "null_rate": 0.05,
    "uniqueness": 0,
    "enum_domain": 0,
    "value_range": 0,
    "freshness": 7,
    "row_volume": 0.40,
    "cross_table_consistency": 0,
    "diff_consistency": 0,
}

SEVERITIES: tuple[str, ...] = ("high", "medium", "low")

ISSUE_STATUSES: tuple[str, ...] = ("open", "ignored", "resolved")


class RuleExecutionError(Exception):
    """单条规则执行失败（不影响同批次其他规则）。"""

    def __init__(self, message: str):
        super().__init__(message)
        self.message = message


def q_ident(name: str) -> str:
    """引用 DuckDB 标识符（表名/列名）。"""
    return '"' + str(name).replace('"', '""') + '"'


def sql_str_literal(value: Any) -> str:
    """字符串 SQL 字面量（单引号转义）。"""
    return "'" + str(value).replace("'", "''") + "'"


def _num_sql(value: Any) -> str:
    if isinstance(value, bool):  # bool 是 int 子类，显式拒绝
        raise RuleExecutionError("数值参数不能是布尔值")
    if isinstance(value, int):
        return str(value)
    f = float(value)
    if not math.isfinite(f):
        raise RuleExecutionError("数值参数必须是有限数字")
    return str(int(f)) if f.is_integer() else repr(f)


def num_out(value: Any) -> Any:
    """阈值的对外 JSON 数值：整数值的 float 归一为 int（0.0 -> 0，7.0 -> 7）。"""
    if value is None:
        return None
    f = float(value)
    return int(f) if f.is_integer() else f


def to_jsonable(value: Any) -> Any:
    """把 DuckDB 返回的 Python 值转换为 JSON 安全值。"""
    if value is None or isinstance(value, (bool, int, str)):
        return value
    if isinstance(value, Decimal):
        f = float(value)
        return f if math.isfinite(f) else str(f)
    if isinstance(value, float):
        return value if math.isfinite(value) else str(value)
    if isinstance(value, datetime):
        return value.isoformat(timespec="seconds")
    if isinstance(value, date):
        return value.isoformat()
    if isinstance(value, dt_time):
        return value.isoformat()
    if isinstance(value, (bytes, bytearray, memoryview)):
        return bytes(value).hex()
    if isinstance(value, (list, tuple)):
        return [to_jsonable(v) for v in value]
    if isinstance(value, dict):
        return {str(k): to_jsonable(v) for k, v in value.items()}
    return str(value)


def _rows_to_dicts(cur) -> list[dict[str, Any]]:
    cols = [d[0] for d in cur.description]
    out: list[dict[str, Any]] = []
    for row in cur.fetchall():
        out.append({k: to_jsonable(v) for k, v in zip(cols, row)})
    return out


def _to_date(value: Any) -> date:
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    if isinstance(value, str):
        s = value.strip()
        try:
            if len(s) >= 10:
                return date.fromisoformat(s[:10])
        except ValueError as exc:
            raise RuleExecutionError(f"无法解析时间值：{value}") from exc
    raise RuleExecutionError(f"时间列值类型无法比较：{value!r}")


def _evaluate_null_rate(con, rule: dict[str, Any], thr: float) -> dict[str, Any]:
    table = rule["table"]
    column = rule["column"]
    tbl = q_ident(table)
    col = q_ident(column)
    total, nulls = con.execute(
        f"SELECT COUNT(*), COUNT(*) FILTER (WHERE {col} IS NULL) FROM {tbl}"
    ).fetchone()
    total = int(total or 0)
    nulls = int(nulls or 0)
    rate = (nulls / total) if total else 0.0
    samples = _rows_to_dicts(
        con.execute(f"SELECT * FROM {tbl} WHERE {col} IS NULL ORDER BY 1 LIMIT 5")
    )
    evidence = {
        "total_rows": total,
        "null_rows": nulls,
        "null_rate": round(rate, 6),
        "threshold": num_out(thr),
        "sample_rows": samples,
    }
    return {"triggered": rate > thr, "evidence": evidence}


def _evaluate_uniqueness(con, rule: dict[str, Any], thr: float) -> dict[str, Any]:
    table = rule["table"]
    params = rule.get("params") or {}
    column = rule.get("column")
    key_cols = params.get("key_columns") or ([column] if column else [])
    key_cols = [str(k) for k in key_cols]
    tbl = q_ident(table)
    keys_sql = ", ".join(q_ident(k) for k in key_cols)
    agg = con.execute(
        f"SELECT COUNT(*) AS groups, COALESCE(SUM(c - 1), 0) AS extra FROM ("
        f"SELECT COUNT(*) AS c FROM {tbl} GROUP BY {keys_sql} HAVING COUNT(*) > 1)"
    ).fetchone()
    dup_groups = int(agg[0] or 0)
    dup_extra = int(agg[1] or 0)
    sample_rows = con.execute(
        f"SELECT {keys_sql}, COUNT(*) AS c FROM {tbl} GROUP BY {keys_sql} "
        f"HAVING COUNT(*) > 1 ORDER BY c DESC, {keys_sql} LIMIT 10"
    ).fetchall()
    sample_keys = [[to_jsonable(v) for v in r[:-1]] for r in sample_rows]
    evidence = {
        "key_columns": key_cols,
        "duplicate_key_groups": dup_groups,
        "duplicate_extra_rows": dup_extra,
        "threshold": num_out(thr),
        "sample_keys": sample_keys,
    }
    return {"triggered": dup_extra > thr, "evidence": evidence}


def _evaluate_enum_domain(con, rule: dict[str, Any], thr: float) -> dict[str, Any]:
    table = rule["table"]
    column = rule["column"]
    params = rule.get("params") or {}
    allowed = params.get("allowed_values") or []
    tbl = q_ident(table)
    col = q_ident(column)
    in_sql = ", ".join(sql_str_literal(v) for v in allowed)
    total = int(con.execute(f"SELECT COUNT(*) FROM {tbl}").fetchone()[0] or 0)
    bad = con.execute(
        f"SELECT {col} AS value, COUNT(*) AS c FROM {tbl} "
        f"WHERE {col} IS NOT NULL AND {col} NOT IN ({in_sql}) GROUP BY 1 ORDER BY c DESC, 1"
    ).fetchall()
    invalid_rows = sum(int(r[1]) for r in bad)
    samples = _rows_to_dicts(
        con.execute(
            f"SELECT * FROM {tbl} WHERE {col} IS NOT NULL AND {col} NOT IN ({in_sql}) "
            f"ORDER BY {col} LIMIT 5"
        )
    )
    evidence = {
        "allowed_values": [to_jsonable(v) for v in allowed],
        "total_rows": total,
        "invalid_rows": invalid_rows,
        "invalid_rate": round(invalid_rows / total, 6) if total else 0.0,
        "threshold": num_out(thr),
        "invalid_values": [{"value": to_jsonable(r[0]), "count": int(r[1])} for r in bad],
        "sample_rows": samples,
    }
    return {"triggered": invalid_rows > thr, "evidence": evidence}


def _value_range_condition_sql(value: Any) -> str:
    """min/max 字面量：数值直接拼；ISO 日期/时间字符串转为 DATE/TIMESTAMP 字面量。"""
    if isinstance(value, bool):
        raise RuleExecutionError("value_range 的 min/max 不能是布尔值")
    if isinstance(value, (int, float)):
        return _num_sql(value)
    if isinstance(value, str):
        s = value.strip()
        try:
            if len(s) == 10:
                date.fromisoformat(s)
                return f"DATE '{s}'"
            datetime.fromisoformat(s)
            return f"TIMESTAMP '{s.replace('T', ' ')}'"
        except ValueError as exc:
            raise RuleExecutionError(f"value_range 的 min/max 不是合法数字或 ISO 时间：{value}") from exc
    raise RuleExecutionError(f"value_range 的 min/max 类型不支持：{type(value).__name__}")


def _evaluate_value_range(con, rule: dict[str, Any], thr: float) -> dict[str, Any]:
    table = rule["table"]
    column = rule["column"]
    params = rule.get("params") or {}
    tbl = q_ident(table)
    col = q_ident(column)

    conds: list[str] = []
    if params.get("min") is not None:
        conds.append(f"{col} < {_value_range_condition_sql(params['min'])}")
    if params.get("max") is not None:
        conds.append(f"{col} > {_value_range_condition_sql(params['max'])}")
    if params.get("gte_column"):
        gc = q_ident(params["gte_column"])
        conds.append(f"({col} IS NOT NULL AND {gc} IS NOT NULL AND {col} < {gc})")
    if params.get("lte_column"):
        lc = q_ident(params["lte_column"])
        conds.append(f"({col} IS NOT NULL AND {lc} IS NOT NULL AND {col} > {lc})")
    if params.get("max_ratio_column"):
        rc = q_ident(params["max_ratio_column"])
        ratio = params.get("max_ratio", 1)
        conds.append(
            f"({col} IS NOT NULL AND {rc} IS NOT NULL AND {col} > {_num_sql(ratio)} * {rc})"
        )
    where = " OR ".join(f"({c})" for c in conds) if conds else "FALSE"

    total = int(con.execute(f"SELECT COUNT(*) FROM {tbl}").fetchone()[0] or 0)
    violating = int(con.execute(f"SELECT COUNT(*) FROM {tbl} WHERE {where}").fetchone()[0] or 0)
    mn, mx = con.execute(f"SELECT MIN({col}), MAX({col}) FROM {tbl} WHERE {col} IS NOT NULL").fetchone()
    samples = _rows_to_dicts(
        con.execute(f"SELECT * FROM {tbl} WHERE {where} ORDER BY 1 LIMIT 5")
    )
    evidence = {
        "conditions": params,
        "total_rows": total,
        "violating_rows": violating,
        "violating_rate": round(violating / total, 6) if total else 0.0,
        "threshold": num_out(thr),
        "column_min": to_jsonable(mn),
        "column_max": to_jsonable(mx),
        "sample_rows": samples,
    }
    return {"triggered": violating > thr, "evidence": evidence}


def _evaluate_freshness(con, rule: dict[str, Any], thr: float, reference_date: date) -> dict[str, Any]:
    table = rule["table"]
    column = rule["column"]
    params = rule.get("params") or {}
    ref_date = reference_date
    if params.get("reference_date"):
        try:
            ref_date = date.fromisoformat(str(params["reference_date"]))
        except ValueError as exc:
            raise RuleExecutionError(
                f"params.reference_date 格式应为 YYYY-MM-DD：{params['reference_date']}"
            ) from exc
    max_time = con.execute(f"SELECT MAX({q_ident(column)}) FROM {q_ident(table)}").fetchone()[0]
    if max_time is None:
        stale_days = 10 ** 6
        max_iso = None
    else:
        max_d = _to_date(max_time)
        stale_days = (ref_date - max_d).days
        if isinstance(max_time, datetime):
            max_iso = max_time.isoformat(timespec="seconds")
        elif isinstance(max_time, date):
            max_iso = max_time.isoformat()
        else:
            max_iso = str(max_time)
    evidence = {
        "column": f"{table}.{column}",
        "max_time": max_iso,
        "reference_date": ref_date.isoformat(),
        "stale_days": int(stale_days),
        "threshold_days": num_out(thr),
    }
    return {"triggered": stale_days > thr, "evidence": evidence}


def _evaluate_row_volume(con, rule: dict[str, Any], thr: float) -> dict[str, Any]:
    table = rule["table"]
    column = rule["column"]
    params = rule.get("params") or {}
    base_months = int(params.get("baseline_months", 3))
    rows = con.execute(
        f"SELECT strftime({q_ident(column)}, '%Y-%m') AS m, COUNT(*) AS c FROM {q_ident(table)} "
        f"WHERE {q_ident(column)} IS NOT NULL GROUP BY 1 ORDER BY 1"
    ).fetchall()
    latest_month = rows[-1][0] if rows else None
    month_entries: list[dict[str, Any]] = []
    anomalies: list[dict[str, Any]] = []
    for i, (m, cnt_raw) in enumerate(rows):
        cnt = int(cnt_raw)
        entry: dict[str, Any] = {
            "month": m,
            "count": cnt,
            "baseline": None,
            "deviation": None,
            "anomaly": False,
            "excluded": m == latest_month,
        }
        if m == latest_month or i == 0:
            month_entries.append(entry)
            continue
        prev = [int(rows[j][1]) for j in range(max(0, i - base_months), i)]
        baseline = sum(prev) / len(prev)
        dev = (cnt - baseline) / baseline if baseline else 0.0
        entry["baseline"] = round(baseline, 2)
        entry["deviation"] = round(dev, 6)
        entry["anomaly"] = abs(dev) > thr
        if entry["anomaly"]:
            anomalies.append({k: entry[k] for k in ("month", "count", "baseline", "deviation")})
        month_entries.append(entry)
    evidence = {
        "time_column": f"{table}.{column}",
        "granularity": "month",
        "baseline_months": base_months,
        "threshold": num_out(thr),
        "latest_month_excluded": latest_month,
        "months": month_entries,
        "anomalies": anomalies,
    }
    return {"triggered": len(anomalies) > 0, "evidence": evidence}


def _evaluate_cross_table(con, rule: dict[str, Any], thr: float) -> dict[str, Any]:
    table = rule["table"]
    column = rule.get("column")
    params = rule.get("params") or {}
    mode = params.get("mode", "orphan")
    if mode == "orphan":
        parent_table = params["parent_table"]
        parent_col = params["parent_column"]
        tbl = q_ident(table)
        col = q_ident(column)
        ptbl = q_ident(parent_table)
        pcol = q_ident(parent_col)
        total = int(con.execute(f"SELECT COUNT(*) FROM {tbl}").fetchone()[0] or 0)
        orphan_rows = int(
            con.execute(
                f"SELECT COUNT(*) FROM {tbl} t WHERE t.{col} IS NOT NULL AND NOT EXISTS "
                f"(SELECT 1 FROM {ptbl} p WHERE p.{pcol} = t.{col})"
            ).fetchone()[0]
            or 0
        )
        samples = con.execute(
            f"SELECT DISTINCT t.{col} FROM {tbl} t WHERE t.{col} IS NOT NULL AND NOT EXISTS "
            f"(SELECT 1 FROM {ptbl} p WHERE p.{pcol} = t.{col}) ORDER BY 1 LIMIT 10"
        ).fetchall()
        evidence = {
            "mode": "orphan",
            "child_table": table,
            "child_column": column,
            "parent_table": parent_table,
            "parent_column": parent_col,
            "total_rows": total,
            "orphan_rows": orphan_rows,
            "orphan_rate": round(orphan_rows / total, 6) if total else 0.0,
            "threshold": num_out(thr),
            "sample_values": [to_jsonable(r[0]) for r in samples],
        }
        return {"triggered": orphan_rows > thr, "evidence": evidence}

    # summary 模式：规则 table 为父表
    child_table = params["child_table"]
    parent_filter = params.get("parent_filter") or "TRUE"
    child_filter = params.get("child_filter") or "TRUE"
    join_key = params.get("join_key", "case_id")
    time_col = params.get("time_column", "accept_time")
    tbl = q_ident(table)
    ctbl = q_ident(child_table)
    jk = q_ident(join_key)
    tc = q_ident(time_col)
    left_rows = con.execute(
        f"SELECT strftime({tc}, '%Y-%m') AS m, COUNT(DISTINCT {jk}) AS c FROM {tbl} "
        f"WHERE ({parent_filter}) AND {tc} IS NOT NULL GROUP BY 1 ORDER BY 1"
    ).fetchall()
    right_rows = con.execute(
        f"SELECT strftime(p.{tc}, '%Y-%m') AS m, COUNT(DISTINCT p.{jk}) AS c FROM {tbl} p "
        f"JOIN {ctbl} c ON c.{jk} = p.{jk} "
        f"WHERE ({child_filter}) AND p.{tc} IS NOT NULL GROUP BY 1 ORDER BY 1"
    ).fetchall()
    left_map = {m: int(c) for m, c in left_rows}
    right_map = {m: int(c) for m, c in right_rows}
    all_months = sorted(set(left_map) | set(right_map))
    mismatched: list[dict[str, Any]] = []
    total_abs = 0
    for m in all_months:
        lc = left_map.get(m, 0)
        rc = right_map.get(m, 0)
        diff = lc - rc
        if abs(diff) > thr:
            total_abs += abs(diff)
            sample = [
                to_jsonable(r[0])
                for r in con.execute(
                    f"SELECT DISTINCT p.{jk} FROM {tbl} p "
                    f"WHERE strftime(p.{tc}, '%Y-%m') = ? AND ({parent_filter}) "
                    f"AND NOT EXISTS (SELECT 1 FROM {ctbl} c WHERE c.{jk} = p.{jk} AND ({child_filter})) "
                    f"ORDER BY 1 LIMIT 10",
                    [m],
                ).fetchall()
            ]
            mismatched.append(
                {
                    "period": m,
                    "left_count": lc,
                    "right_count": rc,
                    "diff": diff,
                    "sample_keys": sample,
                }
            )
    evidence = {
        "mode": "summary",
        "parent_table": table,
        "child_table": child_table,
        "parent_filter": parent_filter,
        "child_filter": child_filter,
        "join_key": join_key,
        "time_column": time_col,
        "granularity": "month",
        "threshold": num_out(thr),
        "mismatched_periods": mismatched,
        "total_abs_diff": total_abs,
    }
    return {"triggered": len(mismatched) > 0, "evidence": evidence}


def _evaluate_diff_consistency(rule: dict[str, Any], thr: float) -> dict[str, Any]:
    params = rule.get("params") or {}
    request: dict[str, Any] = {
        "name": params.get("name") or rule.get("name") or rule.get("id") or "diff_consistency",
        "side_a": params.get("side_a"),
        "side_b": params.get("side_b"),
        "keys": params.get("keys"),
    }
    for key in ("compare_columns", "aggregations", "tolerance", "sample_limit"):
        if key in params and params[key] is not None:
            request[key] = params[key]

    # 懒导入 B4 对拍引擎（app/diff/engine.py）。缺失时给出明确说明，不崩溃其他规则。
    try:
        from app.diff.engine import run_diff  # type: ignore[import-not-found]
    except ImportError as exc:
        raise RuleExecutionError(
            "对拍引擎模块 app.diff.engine 尚未就绪（B4 未交付），diff_consistency 规则暂不可执行"
        ) from exc

    try:
        result = run_diff(request)
    except Exception as exc:  # noqa: BLE001 - 对拍引擎的任何失败都记为规则执行失败
        code = getattr(exc, "code", None)
        msg = getattr(exc, "message", None) or str(exc) or exc.__class__.__name__
        suffix = f"（错误码 {code}）" if code else ""
        raise RuleExecutionError(f"对拍引擎执行失败：{msg}{suffix}") from exc

    if not isinstance(result, dict):
        raise RuleExecutionError("对拍引擎返回结果格式非法（期望 DiffResult 对象）")

    key_diff = result.get("key_diff") or {}
    field_diff = result.get("field_diff") or {}
    agg_list = result.get("aggregation_diff") or []
    only_in_a = int(key_diff.get("only_in_a_count") or 0)
    only_in_b = int(key_diff.get("only_in_b_count") or 0)
    field_rows = int(field_diff.get("diff_rows") or 0)
    agg_count = sum(int(a.get("diff_count") or 0) for a in agg_list if isinstance(a, dict))
    total_diff = only_in_a + only_in_b + field_rows + agg_count
    status = str(result.get("status") or "PASS")
    summary = str(result.get("summary") or "")

    evidence = {
        "diff_task_id": result.get("id"),
        "status": status,
        "only_in_a_count": only_in_a,
        "only_in_b_count": only_in_b,
        "field_diff_rows": field_rows,
        "aggregation_diff_count": agg_count,
        "total_diff": total_diff,
        "summary": summary,
    }
    triggered = status == "FAIL" and total_diff > thr
    return {"triggered": triggered, "evidence": evidence}


def evaluate_rule(
    con,
    rule: dict[str, Any],
    reference_date: date | None = None,
) -> dict[str, Any]:
    """在 DuckDB 连接上执行一条规则，返回 ``{"triggered": bool, "evidence": dict}``。

    ``rule`` 为 API 形态字典：``{id?, name, table, column, rule_type, threshold, params}``。
    """
    ref_date = reference_date or date.today()
    rt = rule.get("rule_type")
    thr_raw = rule.get("threshold")
    thr = float(DEFAULT_THRESHOLDS.get(rt, 0) if thr_raw is None else thr_raw)

    if rt == "null_rate":
        return _evaluate_null_rate(con, rule, thr)
    if rt == "uniqueness":
        return _evaluate_uniqueness(con, rule, thr)
    if rt == "enum_domain":
        return _evaluate_enum_domain(con, rule, thr)
    if rt == "value_range":
        return _evaluate_value_range(con, rule, thr)
    if rt == "freshness":
        return _evaluate_freshness(con, rule, thr, ref_date)
    if rt == "row_volume":
        return _evaluate_row_volume(con, rule, thr)
    if rt == "cross_table_consistency":
        return _evaluate_cross_table(con, rule, thr)
    if rt == "diff_consistency":
        return _evaluate_diff_consistency(rule, thr)
    raise RuleExecutionError(f"不支持的规则类型：{rt}")
