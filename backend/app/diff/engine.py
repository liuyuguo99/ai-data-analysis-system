"""对拍引擎（CONTRACT §4.5 / §5.6 / §9）。

对外核心入口：
    run_diff(request: dict) -> dict        # DiffRequest → DiffResult（同步执行并持久化 diff_tasks）

- 支持 5 种来源：sql / table / qa / dataset / inline；
- SQL / table 经 app.nlq.executor 只读护栏执行，单侧最多 200,000 行（超限 400 SQL_NOT_ALLOWED）；
- 判定规则严格按 §5.6.2：重复键 → FAIL 且跳过字段/聚合对拍；全外连接键对齐；字段差异（NULL 相等、
  数值容差 |a-b| <= abs + rel*|b|）；聚合对拍（sum/avg/min/max/count，全外对齐、分组键升序）；
- 供 /api/diff/run 与 B1 体检 diff_consistency 共用；失败统一抛 ApiError（中文 message）。
"""
from __future__ import annotations

import csv
import io
import json
import math
import re
import time
from datetime import date, datetime, time as dt_time
from decimal import Decimal
from typing import Any

from .. import config, storage
from ..api.errors import ApiError
from ..nlq.executor import execute_readonly_sql

DIFF_MAX_ROWS = 200_000
SIDE_TYPES = ("sql", "table", "qa", "dataset", "inline")
AGG_OPS = ("sum", "count", "avg", "min", "max")
_IDENT_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")


# ---------------------------------------------------------------------------
# 基础工具
# ---------------------------------------------------------------------------
def _err(code: str, message: str, status_code: int = 400) -> ApiError:
    return ApiError(code, message, status_code)


def _is_number(value: Any) -> bool:
    if isinstance(value, bool):
        return False
    if isinstance(value, (int, float, Decimal)):
        try:
            return math.isfinite(float(value))
        except (TypeError, ValueError, OverflowError):
            return False
    return False


def _canon_scalar(value: Any) -> Any:
    """生成可比较/可哈希的规范值（用于键匹配与分组）。"""
    if value is None:
        return None
    if isinstance(value, bool):
        return ("bool", value)
    if isinstance(value, (datetime, date, dt_time)):
        return ("str", value.isoformat())
    if _is_number(value):
        return ("num", float(value))
    if isinstance(value, str):
        return ("str", value)
    if isinstance(value, (bytes, bytearray)):
        return ("str", bytes(value).decode("utf-8", errors="replace"))
    return ("other", json.dumps(_jsonable(value), ensure_ascii=False, sort_keys=True))


def _sort_key_value(value: Any) -> tuple[int, float, str]:
    """分组键升序排序键：数值 < 字符串 < NULL。"""
    if value is None:
        return (2, 0.0, "")
    if isinstance(value, bool):
        return (1, 0.0, "true" if value else "false")
    if _is_number(value):
        return (0, float(value), "")
    if isinstance(value, (datetime, date, dt_time)):
        return (1, 0.0, value.isoformat())
    return (1, 0.0, str(value))


def _sort_key_tuple(values: list[Any]) -> tuple[tuple[int, float, str], ...]:
    return tuple(_sort_key_value(v) for v in values)


def _jsonable(value: Any) -> Any:
    if isinstance(value, Decimal):
        try:
            return float(value)
        except Exception:  # noqa: BLE001
            return str(value)
    if isinstance(value, (datetime, date, dt_time)):
        return value.isoformat()
    if isinstance(value, (bytes, bytearray)):
        return bytes(value).decode("utf-8", errors="replace")
    return value


def _to_jsonable_rows(rows: list[list[Any]]) -> list[list[Any]]:
    return [[_jsonable(v) for v in row] for row in rows]


def _values_equal_numeric_or_value(
    a: Any,
    b: Any,
    abs_tol: float,
    rel_tol: float,
) -> tuple[bool, Any]:
    """比较两个值，返回 (是否相等, 数值差 a-b 或 None)。"""
    if a is None and b is None:
        return True, None
    if a is None or b is None:
        return False, None
    if _is_number(a) and _is_number(b):
        fa = float(a)
        fb = float(b)
        diff = fa - fb
        if isinstance(a, int) and not isinstance(a, bool) and isinstance(b, int) and not isinstance(b, bool):
            diff_out: Any = a - b
        else:
            diff_out = diff
        equal = abs(fa - fb) <= abs_tol + rel_tol * abs(fb)
        return equal, diff_out
    if _canon_scalar(a) == _canon_scalar(b):
        return True, None
    return False, None


# ---------------------------------------------------------------------------
# 数据集文件解析（CSV / XLSX，供上传与 dataset 来源复用）
# ---------------------------------------------------------------------------
_INT_RE = re.compile(r"^[+-]?\d+$")
_FLOAT_RE = re.compile(r"^[+-]?(?:\d+\.\d*|\.\d+|\d+)(?:[eE][+-]?\d+)?$")


def _parse_cell_text(cell: str) -> Any:
    raw = cell.strip()
    if raw == "":
        return None
    if _INT_RE.match(raw):
        try:
            return int(raw)
        except ValueError:
            pass
    if _FLOAT_RE.match(raw) and ("." in raw or "e" in raw.lower()):
        try:
            return float(raw)
        except ValueError:
            pass
    return raw


def _normalize_header_cells(cells: list[Any]) -> list[str]:
    names: list[str] = []
    seen: set[str] = set()
    for cell in cells:
        name = "" if cell is None else str(cell).strip()
        if not name:
            raise _err("INVALID_FILE", "文件表头存在空列名，无法解析", 400)
        if name in seen:
            raise _err("INVALID_FILE", f"文件表头存在重复列名：{name}", 400)
        seen.add(name)
        names.append(name)
    return names


def _parse_csv_content(content: bytes) -> tuple[list[str], list[list[Any]]]:
    text: str | None = None
    last_exc: Exception | None = None
    for enc in ("utf-8-sig", "gbk"):
        try:
            text = content.decode(enc)
            break
        except UnicodeDecodeError as exc:
            last_exc = exc
    if text is None:
        raise _err("INVALID_FILE", f"CSV 文件编码无法识别（支持 UTF-8 / GBK）：{last_exc}", 400)
    reader = csv.reader(io.StringIO(text))
    raw_rows = [r for r in reader if any((c or "").strip() for c in r)]
    if not raw_rows:
        raise _err("INVALID_FILE", "CSV 文件为空（缺少表头与数据）", 400)
    header = _normalize_header_cells(raw_rows[0])
    width = len(header)
    rows: list[list[Any]] = []
    for raw in raw_rows[1:]:
        cells = [_parse_cell_text(c or "") for c in raw[:width]]
        if len(cells) < width:
            cells.extend([None] * (width - len(cells)))
        rows.append(cells)
    return header, rows


def _parse_xlsx_content(content: bytes) -> tuple[list[str], list[list[Any]]]:
    import openpyxl  # 延迟导入，仅上传 XLSX 时需要

    try:
        wb = openpyxl.load_workbook(io.BytesIO(content), read_only=True, data_only=True)
    except Exception as exc:  # noqa: BLE001
        raise _err("INVALID_FILE", f"XLSX 文件无法解析：{exc}", 400) from exc
    try:
        ws = wb.active
        if ws is None:
            raise _err("INVALID_FILE", "XLSX 文件没有可用的工作表", 400)
        raw_rows: list[tuple[Any, ...]] = []
        for r in ws.iter_rows(values_only=True):
            vals = list(r)
            if any(v is not None and str(v).strip() != "" for v in vals):
                raw_rows.append(tuple(vals))
    finally:
        try:
            wb.close()
        except Exception:  # noqa: BLE001
            pass
    if not raw_rows:
        raise _err("INVALID_FILE", "XLSX 文件为空（缺少表头与数据）", 400)
    header = _normalize_header_cells(list(raw_rows[0]))
    width = len(header)
    rows: list[list[Any]] = []
    for raw in raw_rows[1:]:
        cells: list[Any] = []
        for i in range(width):
            v = raw[i] if i < len(raw) else None
            if v is None:
                cells.append(None)
            elif isinstance(v, bool):
                cells.append(v)
            elif isinstance(v, (int, float)):
                cells.append(v if math.isfinite(float(v)) else None)
            elif isinstance(v, Decimal):
                cells.append(float(v))
            elif isinstance(v, (datetime, date, dt_time)):
                cells.append(v.isoformat())
            else:
                s = str(v).strip()
                cells.append(s if s != "" else None)
        rows.append(cells)
    return header, rows


def parse_dataset_content(filename: str, content: bytes) -> tuple[list[str], list[list[Any]]]:
    """按扩展名解析 CSV/XLSX，返回 (列名列表, 二维行)。失败抛 INVALID_FILE。"""
    lower = (filename or "").lower()
    if lower.endswith(".csv"):
        return _parse_csv_content(content)
    if lower.endswith(".xlsx"):
        return _parse_xlsx_content(content)
    raise _err("INVALID_FILE", f"仅支持 CSV 或 XLSX 文件：{filename or '(未命名)'}", 400)


def infer_column_types(columns: list[str], rows: list[list[Any]]) -> list[dict[str, str]]:
    """推断每列类型：全部非空值为数字 → number，否则 string。"""
    types: list[str] = []
    for idx in range(len(columns)):
        values = [row[idx] for row in rows if idx < len(row) and row[idx] is not None]
        if values and all(_is_number(v) for v in values):
            types.append("number")
        else:
            types.append("string")
    return [{"name": name, "type": typ} for name, typ in zip(columns, types)]


# ---------------------------------------------------------------------------
# 来源加载
# ---------------------------------------------------------------------------
def _ensure_meta_tables() -> None:
    try:
        con = storage.get_meta_conn()
        try:
            row = con.execute(
                "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'diff_tasks'"
            ).fetchone()
        finally:
            con.close()
    except Exception:  # noqa: BLE001
        row = None
    if row is None:
        storage.init_meta_db()


def _default_side_label(side: dict[str, Any], prefix: str) -> str:
    label = side.get("label")
    if isinstance(label, str) and label.strip():
        return label.strip()
    typ = side.get("type")
    if typ == "sql":
        return f"{prefix}：SQL 查询"
    if typ == "table":
        return f"{prefix}：表 {side.get('table')}"
    if typ == "qa":
        return f"{prefix}：问答 #{side.get('qa_id')}"
    if typ == "dataset":
        return f"{prefix}：数据集 {side.get('dataset_id')}"
    return f"{prefix}：内联数据"


def _assert_table_exists(table: str) -> None:
    try:
        con = storage.get_demo_conn(read_only=True)
    except FileNotFoundError as exc:
        raise _err("DEMO_DB_NOT_FOUND", str(exc), 500) from exc
    try:
        row = con.execute(
            "SELECT 1 FROM duckdb_tables() WHERE schema_name = 'main' AND table_name = ?",
            [table],
        ).fetchone()
    finally:
        con.close()
    if row is None or table == "demo_meta":
        raise _err("TABLE_NOT_FOUND", f"表不存在：{table}", 400)


def _load_side(side: Any, side_name: str, prefix: str) -> dict[str, Any]:
    if not isinstance(side, dict):
        raise _err("INVALID_DIFF_REQUEST", f"请求缺少 {side_name} 来源对象", 400)
    typ = side.get("type")
    if typ not in SIDE_TYPES:
        raise _err(
            "INVALID_DIFF_REQUEST",
            f"{side_name}.type 非法：{typ!r}（仅支持 {'/'.join(SIDE_TYPES)}）",
            400,
        )
    label = _default_side_label(side, prefix)

    if typ == "sql":
        sql = side.get("sql")
        if not isinstance(sql, str) or not sql.strip():
            raise _err("INVALID_DIFF_REQUEST", f"{side_name}.sql 不能为空（type=sql）", 400)
        res = execute_readonly_sql(sql, max_fetch_rows=DIFF_MAX_ROWS)
        columns = [str(c) for c in res["columns"]]
        rows = res["rows"]
        return {"columns": columns, "rows": rows, "label": label, "type": typ}

    if typ == "table":
        table = side.get("table")
        if not isinstance(table, str) or not table.strip():
            raise _err("INVALID_DIFF_REQUEST", f"{side_name}.table 不能为空（type=table）", 400)
        table = table.strip()
        if not _IDENT_RE.match(table):
            raise _err("INVALID_DIFF_REQUEST", f"{side_name}.table 名称非法：{table!r}", 400)
        _assert_table_exists(table)
        res = execute_readonly_sql(f'SELECT * FROM "{table}"', max_fetch_rows=DIFF_MAX_ROWS)
        columns = [str(c) for c in res["columns"]]
        rows = res["rows"]
        return {"columns": columns, "rows": rows, "label": label, "type": typ}

    if typ == "qa":
        qa_id = side.get("qa_id")
        if isinstance(qa_id, bool) or not isinstance(qa_id, int) or qa_id <= 0:
            raise _err("INVALID_DIFF_REQUEST", f"{side_name}.qa_id 必须是正整数（type=qa）", 400)
        _ensure_meta_tables()
        con = storage.get_meta_conn()
        try:
            row = con.execute(
                "SELECT id, answer_type, answer_json FROM qa_history WHERE id = ?", [qa_id]
            ).fetchone()
        finally:
            con.close()
        if row is None:
            raise _err("QA_NOT_FOUND", f"问答历史不存在：{qa_id}", 404)
        if row["answer_type"] != "answer":
            raise _err(
                "INVALID_DIFF_REQUEST",
                f"问答 #{qa_id} 不是问数答案（answer_type={row['answer_type']}），不能作为对拍来源",
                400,
            )
        try:
            answer = json.loads(row["answer_json"] or "{}")
        except Exception:  # noqa: BLE001
            answer = {}
        table = answer.get("table") if isinstance(answer, dict) else None
        if not isinstance(table, dict):
            raise _err(
                "INVALID_DIFF_REQUEST",
                f"问答 #{qa_id} 没有可用的 table 结果，不能作为对拍来源",
                400,
            )
        raw_cols = table.get("columns")
        col_names: list[str] = []
        if isinstance(raw_cols, list):
            for c in raw_cols:
                if isinstance(c, dict) and isinstance(c.get("name"), str):
                    col_names.append(c["name"])
                elif isinstance(c, str):
                    col_names.append(c)
        if not col_names:
            raise _err(
                "INVALID_DIFF_REQUEST",
                f"问答 #{qa_id} 的 table 缺少列定义，不能作为对拍来源",
                400,
            )
        raw_rows = table.get("rows")
        if not isinstance(raw_rows, list):
            raise _err(
                "INVALID_DIFF_REQUEST",
                f"问答 #{qa_id} 的 table 缺少行数据，不能作为对拍来源",
                400,
            )
        rows: list[list[Any]] = []
        for r in raw_rows:
            if isinstance(r, dict):
                rows.append([r.get(c) for c in col_names])
            elif isinstance(r, list):
                rows.append([r[i] if i < len(r) else None for i in range(len(col_names))])
        return {"columns": col_names, "rows": rows, "label": label, "type": typ}

    if typ == "dataset":
        ds_id = side.get("dataset_id")
        if not isinstance(ds_id, str) or not ds_id.strip():
            raise _err(
                "INVALID_DIFF_REQUEST", f"{side_name}.dataset_id 不能为空（type=dataset）", 400
            )
        ds_id = ds_id.strip()
        _ensure_meta_tables()
        con = storage.get_meta_conn()
        try:
            row = con.execute(
                "SELECT id, filename, row_count FROM diff_datasets WHERE id = ?", [ds_id]
            ).fetchone()
        finally:
            con.close()
        if row is None:
            raise _err("DATASET_NOT_FOUND", f"对拍数据集不存在：{ds_id}", 404)
        filename = row["filename"] or ""
        path = config.UPLOAD_DIR / f"diff_{ds_id}_{filename}"
        if not path.exists():
            raise _err("DATASET_NOT_FOUND", f"对拍数据集文件不存在：{ds_id}", 404)
        try:
            content = path.read_bytes()
            columns, rows = parse_dataset_content(filename, content)
        except ApiError as exc:
            raise _err("INVALID_DIFF_REQUEST", f"对拍数据集解析失败：{exc.message}", 400) from exc
        return {"columns": columns, "rows": rows, "label": label, "type": typ}

    # inline
    cols = side.get("columns")
    rows_raw = side.get("rows")
    if not isinstance(cols, list) or not cols or not all(isinstance(c, str) and c.strip() for c in cols):
        raise _err("INVALID_DIFF_REQUEST", f"{side_name}.columns 必须是非空字符串数组（type=inline）", 400)
    columns = [c.strip() for c in cols]
    if len(set(columns)) != len(columns):
        raise _err("INVALID_DIFF_REQUEST", f"{side_name}.columns 存在重复列名", 400)
    if not isinstance(rows_raw, list):
        raise _err("INVALID_DIFF_REQUEST", f"{side_name}.rows 必须是二维数组（type=inline）", 400)
    rows: list[list[Any]] = []
    for i, row in enumerate(rows_raw):
        if not isinstance(row, list) or len(row) != len(columns):
            raise _err(
                "INVALID_DIFF_REQUEST",
                f"{side_name}.rows 第 {i + 1} 行长度必须与 columns 一致（{len(columns)} 列）",
                400,
            )
        rows.append([_jsonable(v) for v in row])
    return {"columns": columns, "rows": rows, "label": label, "type": typ}


# ---------------------------------------------------------------------------
# 请求校验
# ---------------------------------------------------------------------------
def _validate_unique_columns(columns: list[str], side_name: str) -> None:
    if len(set(columns)) != len(columns):
        raise _err("INVALID_DIFF_REQUEST", f"{side_name} 结果包含重复列名，无法按键对拍", 400)


def _normalize_aggregations(
    raw: Any,
    cols_a: list[str],
    cols_b: list[str],
) -> list[dict[str, Any]]:
    if raw is None:
        return []
    if not isinstance(raw, list):
        raise _err("INVALID_DIFF_REQUEST", "aggregations 必须是数组", 400)
    out: list[dict[str, Any]] = []
    set_a, set_b = set(cols_a), set(cols_b)
    for idx, item in enumerate(raw):
        if not isinstance(item, dict):
            raise _err("INVALID_DIFF_REQUEST", f"aggregations[{idx}] 必须是对象", 400)
        name = item.get("name")
        if not isinstance(name, str) or not name.strip():
            raise _err("INVALID_DIFF_REQUEST", f"aggregations[{idx}].name 必须是非空字符串", 400)
        dims = item.get("dimensions", [])
        if dims is None:
            dims = []
        if not isinstance(dims, list) or not all(isinstance(d, str) and d.strip() for d in dims):
            raise _err(
                "INVALID_DIFF_REQUEST", f"aggregations[{idx}].dimensions 必须是字符串数组", 400
            )
        dims = [d.strip() for d in dims]
        if len(set(dims)) != len(dims):
            raise _err("INVALID_DIFF_REQUEST", f"aggregations[{idx}].dimensions 存在重复列", 400)
        agg = item.get("agg")
        if agg not in AGG_OPS:
            raise _err(
                "INVALID_DIFF_REQUEST",
                f"aggregations[{idx}].agg 非法：{agg!r}（仅支持 {'/'.join(AGG_OPS)}）",
                400,
            )
        measure = item.get("measure")
        if not isinstance(measure, str) or not measure.strip():
            raise _err(
                "INVALID_DIFF_REQUEST", f"aggregations[{idx}].measure 必须是非空字符串", 400
            )
        measure = measure.strip()
        missing: list[str] = []
        for d in dims:
            if d not in set_a or d not in set_b:
                missing.append(d)
        if agg == "count" and measure == "*":
            pass
        else:
            if measure == "*":
                raise _err(
                    "INVALID_DIFF_REQUEST",
                    f"aggregations[{idx}] 的 measure='*' 仅支持 agg='count'",
                    400,
                )
            if measure not in set_a or measure not in set_b:
                missing.append(measure)
        if missing:
            raise _err(
                "COLUMN_NOT_FOUND",
                f"聚合对拍「{name.strip()}」引用的列在两侧不存在：{'、'.join(dict.fromkeys(missing))}",
                400,
            )
        out.append(
            {
                "name": name.strip(),
                "dimensions": dims,
                "measure": measure,
                "agg": agg,
            }
        )
    return out


def _normalize_tolerance(raw: Any) -> dict[str, float]:
    if raw is None:
        return {"abs": 0.0, "rel": 0.0}
    if not isinstance(raw, dict):
        raise _err("INVALID_DIFF_REQUEST", "tolerance 必须是对象 {abs, rel}", 400)
    out: dict[str, float] = {"abs": 0.0, "rel": 0.0}
    for key in ("abs", "rel"):
        if key in raw and raw[key] is not None:
            val = raw[key]
            if isinstance(val, bool) or not isinstance(val, (int, float)) or not math.isfinite(float(val)):
                raise _err("INVALID_DIFF_REQUEST", f"tolerance.{key} 必须是非负数字", 400)
            if float(val) < 0:
                raise _err("INVALID_DIFF_REQUEST", f"tolerance.{key} 必须是非负数字", 400)
            out[key] = float(val)
    return out


def _normalize_sample_limit(raw: Any) -> int:
    if raw is None:
        return 50
    if isinstance(raw, bool) or not isinstance(raw, int) or not (1 <= raw <= 500):
        raise _err("INVALID_DIFF_REQUEST", "sample_limit 必须是 1~500 的整数", 400)
    return int(raw)


# ---------------------------------------------------------------------------
# 键索引与对拍计算
# ---------------------------------------------------------------------------
def _build_key_index(
    rows: list[list[Any]],
    idx_map: dict[str, int],
    keys: list[str],
) -> tuple[dict[tuple[Any, ...], int], dict[tuple[Any, ...], int], list[tuple[Any, ...]]]:
    counts: dict[tuple[Any, ...], int] = {}
    first: dict[tuple[Any, ...], int] = {}
    order: list[tuple[Any, ...]] = []
    key_idx = [idx_map[k] for k in keys]
    for i, row in enumerate(rows):
        kv = tuple(_canon_scalar(row[j]) for j in key_idx)
        if kv in counts:
            counts[kv] += 1
        else:
            counts[kv] = 1
            first[kv] = i
            order.append(kv)
    return counts, first, order


def _key_object(row: list[Any], idx_map: dict[str, int], keys: list[str]) -> dict[str, Any]:
    return {k: _jsonable(row[idx_map[k]]) for k in keys}


def _aggregate_side(
    columns: list[str],
    rows: list[list[Any]],
    agg: dict[str, Any],
    abs_tol: float,
    rel_tol: float,
) -> tuple[dict[tuple[Any, ...], Any], dict[tuple[Any, ...], dict[str, Any]]]:
    """按 dimensions 分组聚合，返回 (group_key → value, group_key → key_obj)。"""
    idx_map = {c: i for i, c in enumerate(columns)}
    dims: list[str] = agg["dimensions"]
    measure: str = agg["measure"]
    op: str = agg["agg"]

    groups: dict[tuple[Any, ...], dict[str, Any]] = {}
    if not dims:
        groups[()] = {"key_obj": {}, "count": 0, "values": []}

    m_idx = idx_map.get(measure) if measure != "*" else None
    for row in rows:
        key_obj = {d: _jsonable(row[idx_map[d]]) for d in dims}
        gk = tuple(_canon_scalar(row[idx_map[d]]) for d in dims)
        entry = groups.get(gk)
        if entry is None:
            entry = {"key_obj": key_obj, "count": 0, "values": []}
            groups[gk] = entry
        if op == "count":
            if measure == "*":
                entry["count"] += 1
            else:
                if m_idx is not None and row[m_idx] is not None:
                    entry["count"] += 1
        else:
            val = row[m_idx] if m_idx is not None else None
            if val is not None and _is_number(val):
                entry["values"].append(val)

    result_vals: dict[tuple[Any, ...], Any] = {}
    key_objs: dict[tuple[Any, ...], dict[str, Any]] = {}
    for gk, entry in groups.items():
        key_objs[gk] = entry["key_obj"]
        if op == "count":
            result_vals[gk] = entry["count"]
            continue
        values = entry["values"]
        if not values:
            result_vals[gk] = None
            continue
        if op == "sum":
            if all(isinstance(v, int) and not isinstance(v, bool) for v in values):
                result_vals[gk] = sum(values)
            else:
                result_vals[gk] = float(sum(float(v) for v in values))
        elif op == "avg":
            result_vals[gk] = float(sum(float(v) for v in values)) / len(values)
        elif op == "min":
            result_vals[gk] = min(values, key=lambda v: float(v))
        elif op == "max":
            result_vals[gk] = max(values, key=lambda v: float(v))
        else:  # pragma: no cover - 已在入口校验
            result_vals[gk] = None
    return result_vals, key_objs


def _compute_aggregations(
    *,
    aggs: list[dict[str, Any]],
    columns_a: list[str],
    rows_a: list[list[Any]],
    columns_b: list[str],
    rows_b: list[list[Any]],
    abs_tol: float,
    rel_tol: float,
) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for agg in aggs:
        dims = agg["dimensions"]
        vals_a, keys_a = _aggregate_side(columns_a, rows_a, agg, abs_tol, rel_tol)
        vals_b, keys_b = _aggregate_side(columns_b, rows_b, agg, abs_tol, rel_tol)

        all_gks: list[tuple[Any, ...]] = list(vals_a.keys())
        for gk in vals_b.keys():
            if gk not in vals_a:
                all_gks.append(gk)

        def _sort_key(gk: tuple[Any, ...]) -> tuple[tuple[int, float, str], ...]:
            key_obj = keys_a.get(gk) or keys_b.get(gk) or {}
            return _sort_key_tuple([key_obj.get(d) for d in dims])

        all_gks.sort(key=_sort_key)

        rows_out: list[dict[str, Any]] = []
        diff_count = 0
        for gk in all_gks:
            present_a = gk in vals_a
            present_b = gk in vals_b
            key_obj = keys_a.get(gk) or keys_b.get(gk) or {}
            va = vals_a.get(gk) if present_a else None
            vb = vals_b.get(gk) if present_b else None
            if present_a and present_b:
                equal, diff = _values_equal_numeric_or_value(va, vb, abs_tol, rel_tol)
            else:
                equal, diff = False, None
            if not equal:
                diff_count += 1
            rows_out.append(
                {
                    "key": {d: key_obj.get(d) for d in dims},
                    "a": va,
                    "b": vb,
                    "diff": diff,
                    "equal": bool(equal),
                }
            )
        out.append(
            {
                "name": agg["name"],
                "dimensions": list(dims),
                "measure": agg["measure"],
                "agg": agg["agg"],
                "rows": rows_out,
                "diff_count": diff_count,
                "all_equal": diff_count == 0,
            }
        )
    return out


def _compare_sides(
    *,
    columns_a: list[str],
    rows_a: list[list[Any]],
    columns_b: list[str],
    rows_b: list[list[Any]],
    keys: list[str],
    compare_columns: list[str],
    aggs: list[dict[str, Any]],
    tolerance: dict[str, float],
    sample_limit: int,
) -> dict[str, Any]:
    idx_a = {c: i for i, c in enumerate(columns_a)}
    idx_b = {c: i for i, c in enumerate(columns_b)}
    abs_tol = tolerance["abs"]
    rel_tol = tolerance["rel"]

    counts_a, first_a, order_a = _build_key_index(rows_a, idx_a, keys)
    counts_b, first_b, order_b = _build_key_index(rows_b, idx_b, keys)

    duplicate_a = sum(c - 1 for c in counts_a.values() if c > 1)
    duplicate_b = sum(c - 1 for c in counts_b.values() if c > 1)
    truncated = False

    dup_samples_a: list[dict[str, Any]] = []
    if duplicate_a > 0:
        for kv in order_a:
            if counts_a[kv] > 1:
                if len(dup_samples_a) < sample_limit:
                    dup_samples_a.append(_key_object(rows_a[first_a[kv]], idx_a, keys))
                else:
                    truncated = True
                    break
    dup_samples_b: list[dict[str, Any]] = []
    if duplicate_b > 0:
        for kv in order_b:
            if counts_b[kv] > 1:
                if len(dup_samples_b) < sample_limit:
                    dup_samples_b.append(_key_object(rows_b[first_b[kv]], idx_b, keys))
                else:
                    truncated = True
                    break

    key_check = {
        "ok": duplicate_a == 0 and duplicate_b == 0,
        "duplicate_keys_a": duplicate_a,
        "duplicate_keys_b": duplicate_b,
        "samples_a": dup_samples_a,
        "samples_b": dup_samples_b,
    }
    row_count = {"a": len(rows_a), "b": len(rows_b), "diff": len(rows_a) - len(rows_b)}

    if not key_check["ok"]:
        key_diff = {
            "only_in_a_count": 0,
            "only_in_b_count": 0,
            "common_count": 0,
            "only_in_a": [],
            "only_in_b": [],
        }
        field_diff = {
            "common_rows": 0,
            "diff_rows": 0,
            "diff_rate": 0.0,
            "by_column": [],
            "samples": [],
        }
        return {
            "key_check": key_check,
            "row_count": row_count,
            "key_diff": key_diff,
            "field_diff": field_diff,
            "aggregation_diff": [],
            "summary": (
                f"行数 {row_count['a']} vs {row_count['b']}（差 {row_count['diff']:+d}）；"
                f"重复键：A 侧多出 {duplicate_a} 行、B 侧多出 {duplicate_b} 行，"
                f"未进行字段与聚合对拍；结论 FAIL"
            ),
            "samples_truncated": truncated,
        }

    only_in_a_keys: list[tuple[Any, ...]] = [kv for kv in order_a if kv not in counts_b]
    only_in_b_keys: list[tuple[Any, ...]] = [kv for kv in order_b if kv not in counts_a]
    common_keys: list[tuple[Any, ...]] = [kv for kv in order_a if kv in counts_b]
    common_count = len(common_keys)

    only_in_a_samples: list[dict[str, Any]] = []
    for kv in only_in_a_keys:
        if len(only_in_a_samples) < sample_limit:
            only_in_a_samples.append(_key_object(rows_a[first_a[kv]], idx_a, keys))
        else:
            truncated = True
            break
    only_in_b_samples: list[dict[str, Any]] = []
    for kv in only_in_b_keys:
        if len(only_in_b_samples) < sample_limit:
            only_in_b_samples.append(_key_object(rows_b[first_b[kv]], idx_b, keys))
        else:
            truncated = True
            break

    key_diff = {
        "only_in_a_count": len(only_in_a_keys),
        "only_in_b_count": len(only_in_b_keys),
        "common_count": common_count,
        "only_in_a": only_in_a_samples,
        "only_in_b": only_in_b_samples,
    }

    # 字段差异
    col_samples: dict[str, list[dict[str, Any]]] = {c: [] for c in compare_columns}
    col_counts: dict[str, int] = {c: 0 for c in compare_columns}
    col_truncated: set[str] = set()
    samples: list[dict[str, Any]] = []
    diff_rows = 0

    for kv in common_keys:
        ra = rows_a[first_a[kv]]
        rb = rows_b[first_b[kv]]
        key_obj = {k: _jsonable(ra[idx_a[k]]) for k in keys}
        row_diff = False
        for col in compare_columns:
            va = _jsonable(ra[idx_a[col]]) if idx_a[col] < len(ra) else None
            vb = _jsonable(rb[idx_b[col]]) if idx_b[col] < len(rb) else None
            equal, diff = _values_equal_numeric_or_value(va, vb, abs_tol, rel_tol)
            if equal:
                continue
            row_diff = True
            col_counts[col] += 1
            if len(samples) < sample_limit:
                samples.append(
                    {"key": key_obj, "column": col, "a": va, "b": vb, "diff": diff}
                )
            else:
                truncated = True
            if col not in col_truncated:
                lst = col_samples[col]
                if len(lst) < sample_limit:
                    item = dict(key_obj)
                    item.update({"a": va, "b": vb, "diff": diff})
                    lst.append(item)
                else:
                    col_truncated.add(col)
                    truncated = True
        if row_diff:
            diff_rows += 1

    diff_rate = (diff_rows / common_count) if common_count else 0.0
    field_diff = {
        "common_rows": common_count,
        "diff_rows": diff_rows,
        "diff_rate": diff_rate,
        "by_column": [
            {"column": col, "diff_count": col_counts[col], "samples": col_samples[col]}
            for col in compare_columns
        ],
        "samples": samples,
    }

    aggregation_diff = _compute_aggregations(
        aggs=aggs,
        columns_a=columns_a,
        rows_a=rows_a,
        columns_b=columns_b,
        rows_b=rows_b,
        abs_tol=abs_tol,
        rel_tol=rel_tol,
    )

    agg_diff_count = sum(a["diff_count"] for a in aggregation_diff)
    passed = (
        key_check["ok"]
        and row_count["diff"] == 0
        and key_diff["only_in_a_count"] == 0
        and key_diff["only_in_b_count"] == 0
        and field_diff["diff_rows"] == 0
        and all(a["all_equal"] for a in aggregation_diff)
    )
    status = "PASS" if passed else "FAIL"
    summary = (
        f"行数 {row_count['a']} vs {row_count['b']}（差 {row_count['diff']:+d}）；"
        f"键差集 A\\B {key_diff['only_in_a_count']}、B\\A {key_diff['only_in_b_count']}；"
        f"字段差异 {field_diff['diff_rows']} 行；"
        f"聚合对拍不一致 {agg_diff_count} 项；结论 {status}"
    )
    return {
        "key_check": key_check,
        "row_count": row_count,
        "key_diff": key_diff,
        "field_diff": field_diff,
        "aggregation_diff": aggregation_diff,
        "summary": summary,
        "samples_truncated": truncated,
        "status": status,
    }


# ---------------------------------------------------------------------------
# 对外入口
# ---------------------------------------------------------------------------
def run_diff(request: dict) -> dict:
    """执行一次对拍并持久化 diff_tasks，返回 DiffResult（CONTRACT §5.6.2）。"""
    if not isinstance(request, dict):
        raise _err("INVALID_DIFF_REQUEST", "对拍请求体必须是 JSON 对象", 400)
    start = time.perf_counter()

    name_raw = request.get("name")
    name = name_raw.strip() if isinstance(name_raw, str) and name_raw.strip() else "对拍任务"

    side_a_ref = request.get("side_a")
    side_b_ref = request.get("side_b")
    side_a = _load_side(side_a_ref, "side_a", "A侧")
    side_b = _load_side(side_b_ref, "side_b", "B侧")

    cols_a = side_a["columns"]
    cols_b = side_b["columns"]
    rows_a = side_a["rows"]
    rows_b = side_b["rows"]
    _validate_unique_columns(cols_a, "A 侧")
    _validate_unique_columns(cols_b, "B 侧")
    set_a, set_b = set(cols_a), set(cols_b)

    keys_raw = request.get("keys")
    if not isinstance(keys_raw, list) or not keys_raw:
        raise _err("INVALID_DIFF_REQUEST", "keys 必须是非空字符串数组", 400)
    keys: list[str] = []
    for k in keys_raw:
        if not isinstance(k, str) or not k.strip():
            raise _err("INVALID_DIFF_REQUEST", "keys 元素必须是非空字符串", 400)
        keys.append(k.strip())
    if len(set(keys)) != len(keys):
        raise _err("INVALID_DIFF_REQUEST", "keys 存在重复列", 400)
    missing_keys = [k for k in keys if k not in set_a or k not in set_b]
    if missing_keys:
        raise _err(
            "KEY_COLUMN_MISSING",
            f"对齐键在两侧结果中缺失：{'、'.join(missing_keys)}",
            400,
        )

    compare_raw = request.get("compare_columns")
    if compare_raw is None:
        compare_columns = [c for c in cols_a if c not in keys and c in set_b]
    else:
        if not isinstance(compare_raw, list) or not all(
            isinstance(c, str) and c.strip() for c in compare_raw
        ):
            raise _err("INVALID_DIFF_REQUEST", "compare_columns 必须是字符串数组或 null", 400)
        compare_columns = []
        for c in compare_raw:
            c = c.strip()
            if c not in compare_columns:
                compare_columns.append(c)
        missing_cols = [c for c in compare_columns if c not in set_a or c not in set_b]
        if missing_cols:
            raise _err(
                "COLUMN_NOT_FOUND",
                f"对比列在两侧结果中不存在：{'、'.join(missing_cols)}",
                400,
            )

    aggs = _normalize_aggregations(request.get("aggregations"), cols_a, cols_b)
    tolerance = _normalize_tolerance(request.get("tolerance"))
    sample_limit = _normalize_sample_limit(request.get("sample_limit"))

    computed = _compare_sides(
        columns_a=cols_a,
        rows_a=rows_a,
        columns_b=cols_b,
        rows_b=rows_b,
        keys=keys,
        compare_columns=compare_columns,
        aggs=aggs,
        tolerance=tolerance,
        sample_limit=sample_limit,
    )

    created_at = storage.now_iso()
    duration_ms = int((time.perf_counter() - start) * 1000)

    side_a_out = {
        "ref": side_a_ref,
        "label": side_a["label"],
        "row_count": len(rows_a),
        "column_names": cols_a,
    }
    side_b_out = {
        "ref": side_b_ref,
        "label": side_b["label"],
        "row_count": len(rows_b),
        "column_names": cols_b,
    }

    status = computed.get("status")
    if status is None:
        status = "PASS" if computed["key_check"]["ok"] else "FAIL"

    result: dict[str, Any] = {
        "id": None,
        "name": name,
        "status": status,
        "created_at": created_at,
        "duration_ms": duration_ms,
        "keys": keys,
        "compare_columns": compare_columns,
        "tolerance": tolerance,
        "side_a": side_a_out,
        "side_b": side_b_out,
        "key_check": computed["key_check"],
        "row_count": computed["row_count"],
        "key_diff": computed["key_diff"],
        "field_diff": computed["field_diff"],
        "aggregation_diff": computed["aggregation_diff"],
        "summary": computed["summary"],
        "samples_truncated": bool(computed["samples_truncated"]),
    }

    # 持久化 diff_tasks（result_json 存完整 DiffResult，含 id）
    _ensure_meta_tables()
    con = storage.get_meta_conn()
    try:
        cur = con.execute(
            "INSERT INTO diff_tasks (name, side_a_ref_json, side_b_ref_json, keys_json, "
            "compare_columns_json, tolerance_json, agg_json, status, result_json, duration_ms, created_at) "
            "VALUES (?,?,?,?,?,?,?,?,?,?,?)",
            (
                name,
                json.dumps(side_a_ref, ensure_ascii=False),
                json.dumps(side_b_ref, ensure_ascii=False),
                json.dumps(keys, ensure_ascii=False),
                json.dumps(compare_raw, ensure_ascii=False),
                json.dumps(tolerance, ensure_ascii=False),
                json.dumps(request.get("aggregations") or [], ensure_ascii=False),
                status,
                "{}",
                duration_ms,
                created_at,
            ),
        )
        diff_id = int(cur.lastrowid)
        result["id"] = diff_id
        con.execute(
            "UPDATE diff_tasks SET result_json = ? WHERE id = ?",
            (json.dumps(result, ensure_ascii=False), diff_id),
        )
        con.commit()
    except Exception:
        con.rollback()
        raise
    finally:
        con.close()
    return result


__all__ = [
    "run_diff",
    "DIFF_MAX_ROWS",
    "parse_dataset_content",
    "infer_column_types",
]
