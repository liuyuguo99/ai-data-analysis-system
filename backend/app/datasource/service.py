"""数据源模块服务层（B1）：CSV 上传导入、表画像与元数据缓存。"""
from __future__ import annotations

import csv
import io
import json
import math
import re
import uuid
from datetime import date, datetime, time as dt_time
from decimal import Decimal
from pathlib import Path
from typing import Any

from .. import config, storage

MAX_UPLOAD_BYTES = 20 * 1024 * 1024
ALLOWED_ENCODINGS = ("auto", "utf-8", "gbk")
TABLE_NAME_PATTERN = re.compile(r"^[a-z_][a-z0-9_]{1,63}$")

TABLE_DESCRIPTIONS: dict[str, str] = {
    "dim_region": "区县维度表（虚构区县，8 行）",
    "dim_department": "部门维度表（虚构科室，10 行）",
    "dim_item": "政务服务事项维度表（72 行）",
    "cases": "办件主表（受理、办结、状态、时限等）",
    "case_steps": "办理环节表（受理/审核/审批/办结/发证）",
    "case_evals": "办件评价表（满意度评分与评价标签）",
}


def _api_error(code: str, message: str, status_code: int = 400):
    """延迟导入 ApiError，避免 app.api 与 app.datasource 之间的循环导入。"""
    from ..api.errors import ApiError

    return ApiError(code, message, status_code)


def _q_ident(name: str) -> str:
    return '"' + str(name).replace('"', '""') + '"'


def _to_jsonable(value: Any) -> Any:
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
        return [_to_jsonable(v) for v in value]
    if isinstance(value, dict):
        return {str(k): _to_jsonable(v) for k, v in value.items()}
    return str(value)


def _open_demo(read_only: bool):
    try:
        return storage.get_demo_conn(read_only=read_only)
    except FileNotFoundError as exc:
        raise _api_error("DEMO_DB_NOT_FOUND", str(exc), 500) from exc


def _safe_basename(filename: str) -> str:
    raw = (filename or "").replace("\\", "/").split("/")[-1].strip()
    return raw or "upload.csv"


def _safe_file_component(name: str) -> str:
    cleaned = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", name).strip()
    return cleaned or "upload.csv"


def clean_table_name(filename: str) -> str:
    """按 CONTRACT §4.1 由文件名清洗表名：小写字母数字下划线，非 upload_ 开头则加前缀。"""
    base = _safe_basename(filename)
    stem = Path(base).stem
    s = re.sub(r"[^a-z0-9_]+", "_", stem.lower())
    s = re.sub(r"_+", "_", s).strip("_")
    if not s:
        s = "csv"
    if s[0].isdigit():
        s = "upload_" + s
    if not s.startswith("upload_"):
        s = "upload_" + s
    if len(s) > 64:
        s = s[:64].rstrip("_")
    if len(s) < 2:  # 理论不可达（已有 upload_ 前缀）
        s = "upload_t"
    return s


def _decode_csv_bytes(content: bytes, encoding: str) -> tuple[str, str]:
    enc = (encoding or "auto").strip().lower()
    if enc not in ALLOWED_ENCODINGS:
        raise _api_error(
            "INVALID_FILE",
            f"不支持的编码：{encoding}（仅支持 auto / utf-8 / gbk）",
            400,
        )
    if enc == "auto":
        try:
            return content.decode("utf-8-sig"), "utf-8"
        except UnicodeDecodeError:
            pass
        try:
            return content.decode("gbk"), "gbk"
        except UnicodeDecodeError as exc:
            raise _api_error(
                "INVALID_FILE",
                "文件编码无法识别（已尝试 UTF-8 与 GBK，请确认文件内容或编码参数）",
                400,
            ) from exc
    if enc == "utf-8":
        try:
            return content.decode("utf-8-sig"), "utf-8"
        except UnicodeDecodeError as exc:
            raise _api_error("INVALID_FILE", "文件不是合法的 UTF-8 编码", 400) from exc
    try:
        return content.decode("gbk"), "gbk"
    except UnicodeDecodeError as exc:
        raise _api_error("INVALID_FILE", "文件不是合法的 GBK 编码", 400) from exc


def _validate_csv_text(text: str) -> None:
    """用 Python csv 模块做结构校验：表头非空、各数据行列数与表头一致。"""
    if "\x00" in text:
        raise _api_error("INVALID_FILE", "文件包含二进制内容，不是合法的 CSV 文本", 400)
    reader = csv.reader(io.StringIO(text))
    try:
        header = next(reader, None)
        if not header:
            raise _api_error("INVALID_FILE", "CSV 文件缺少表头行", 400)
        if all(not str(h).strip() for h in header):
            raise _api_error("INVALID_FILE", "CSV 表头为空，无法推断列名", 400)
        ncols = len(header)
        for row in reader:
            if not row:
                continue
            if len(row) != ncols:
                raise _api_error(
                    "INVALID_FILE",
                    f"CSV 结构非法：表头 {ncols} 列，但存在 {len(row)} 列的数据行",
                    400,
                )
    except csv.Error as exc:
        raise _api_error("INVALID_FILE", f"CSV 解析失败：{exc}", 400) from exc


def _short_err(exc: Exception, limit: int = 180) -> str:
    msg = str(exc).strip().splitlines()[0] if str(exc).strip() else exc.__class__.__name__
    return msg[:limit]


def upload_csv(
    filename: str | None,
    content: bytes,
    table_name: str | None = None,
    encoding: str = "auto",
    datasource_name: str | None = None,
) -> dict[str, Any]:
    """校验并导入 CSV 到 DuckDB（与演示库同一文件，main schema），写元数据并返回 201 结构。"""
    base_filename = _safe_basename(filename or "")
    if not (filename or "").strip():
        raise _api_error("INVALID_FILE", "上传文件缺少文件名", 400)
    if not base_filename.lower().endswith(".csv"):
        raise _api_error("INVALID_FILE", f"仅支持 .csv 文件：{base_filename}", 400)
    if len(content) == 0:
        raise _api_error("EMPTY_FILE", "上传文件为空，请选择包含数据的 CSV 文件", 400)

    text, detected_encoding = _decode_csv_bytes(content, encoding)
    if not text.strip():
        raise _api_error("EMPTY_FILE", "上传文件内容为空，请选择包含数据的 CSV 文件", 400)
    _validate_csv_text(text)

    provided = (table_name or "").strip()
    if provided:
        if not TABLE_NAME_PATTERN.match(provided):
            raise _api_error(
                "INVALID_FILE",
                f"表名非法：{provided}（需匹配 ^[a-z_][a-z0-9_]{{1,63}}$）",
                400,
            )
        tbl_name = provided
    else:
        tbl_name = clean_table_name(base_filename)

    ds_name = (datasource_name or "").strip() or base_filename

    # 落盘：统一以 UTF-8 保存（保证 GBK 文件也能被 DuckDB 正确读取）
    config.UPLOAD_DIR.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d")
    safe_component = _safe_file_component(base_filename)
    saved_path: Path | None = None
    for _ in range(10):
        candidate = config.UPLOAD_DIR / f"{stamp}_{uuid.uuid4().hex[:6]}_{safe_component}"
        if not candidate.exists():
            saved_path = candidate
            break
    if saved_path is None:
        raise _api_error("INTERNAL_ERROR", "生成上传文件路径失败，请重试", 500)
    saved_path.write_bytes(text.encode("utf-8"))
    rel_path = config.rel_path(saved_path)

    con = _open_demo(read_only=False)
    table_created = False
    try:
        exists = con.execute(
            "SELECT 1 FROM duckdb_tables() WHERE schema_name = 'main' AND table_name = ?",
            [tbl_name],
        ).fetchone()
        if exists is not None:
            raise _api_error("TABLE_EXISTS", f"目标表已存在：{tbl_name}，请更换表名", 409)
        try:
            con.execute(
                f"CREATE TABLE {_q_ident(tbl_name)} AS "
                "SELECT * FROM read_csv_auto(?, header=true, sample_size=-1)",
                [saved_path.as_posix()],
            )
        except Exception as exc:  # noqa: BLE001
            raise _api_error(
                "INVALID_FILE", f"CSV 解析失败，无法导入：{_short_err(exc)}", 400
            ) from exc
        table_created = True
        col_rows = con.execute(
            "SELECT column_name, data_type, is_nullable, column_index FROM duckdb_columns() "
            "WHERE schema_name = 'main' AND table_name = ? ORDER BY column_index",
            [tbl_name],
        ).fetchall()
        if not col_rows:
            raise _api_error("INVALID_FILE", "CSV 未解析出任何列，无法建表", 400)
        row_count = int(con.execute(f"SELECT COUNT(*) FROM {_q_ident(tbl_name)}").fetchone()[0] or 0)
        now = storage.now_iso()

        with storage.meta_conn() as mcon:
            dcur = mcon.execute(
                "INSERT INTO datasources "
                "(type, name, path, table_name, status, config_json, created_at) "
                "VALUES ('csv_upload', ?, ?, ?, 'connected', ?, ?)",
                (
                    ds_name,
                    rel_path,
                    tbl_name,
                    json.dumps(
                        {
                            "original_filename": base_filename,
                            "encoding": detected_encoding,
                        },
                        ensure_ascii=False,
                    ),
                    now,
                ),
            )
            ds_id = int(dcur.lastrowid)
            description = f"CSV 上传表（{base_filename}）"
            tcur = mcon.execute(
                "INSERT INTO tables "
                "(datasource_id, table_name, row_count, column_count, description, "
                " profile_updated_at, created_at) VALUES (?, ?, ?, ?, ?, NULL, ?)",
                (ds_id, tbl_name, row_count, len(col_rows), description, now),
            )
            table_id = int(tcur.lastrowid)
            for r in col_rows:
                mcon.execute(
                    "INSERT INTO columns "
                    "(table_id, column_name, ordinal, data_type, nullable, profile_json, updated_at) "
                    "VALUES (?, ?, ?, ?, ?, NULL, ?)",
                    (
                        table_id,
                        r[0],
                        int(r[3]),
                        r[1],
                        1 if r[2] else 0,
                        now,
                    ),
                )
    except Exception:
        if table_created:
            try:
                con.execute(f"DROP TABLE IF EXISTS {_q_ident(tbl_name)}")
            except Exception:  # noqa: BLE001
                pass
        try:
            saved_path.unlink()
        except Exception:  # noqa: BLE001
            pass
        raise
    finally:
        con.close()

    return {
        "id": ds_id,
        "type": "csv_upload",
        "name": ds_name,
        "path": rel_path,
        "table_name": tbl_name,
        "status": "connected",
        "columns": [{"name": r[0], "type": r[1]} for r in col_rows],
        "row_count": row_count,
        "created_at": now,
    }


# ---------------------------------------------------------------------------
# 表画像
# ---------------------------------------------------------------------------


def _profile_column(
    con,
    table: str,
    column_name: str,
    data_type: str,
    nullable: bool,
    ordinal: int,
    total_rows: int,
) -> dict[str, Any]:
    tbl = _q_ident(table)
    col = _q_ident(column_name)
    total = total_rows
    mn = None
    mx = None
    try:
        total_raw, null_raw, distinct_raw, mn, mx = con.execute(
            f"SELECT COUNT(*), COUNT(*) FILTER (WHERE {col} IS NULL), "
            f"COUNT(DISTINCT {col}), MIN({col}), MAX({col}) FROM {tbl}"
        ).fetchone()
    except Exception:  # noqa: BLE001 - 某些类型不支持 MIN/MAX
        total_raw, null_raw, distinct_raw = con.execute(
            f"SELECT COUNT(*), COUNT(*) FILTER (WHERE {col} IS NULL), "
            f"COUNT(DISTINCT {col}) FROM {tbl}"
        ).fetchone()
        mn = None
        mx = None
    total = int(total_raw or 0)
    null_count = int(null_raw or 0)
    distinct_count = int(distinct_raw or 0)
    null_rate = round(null_count / total, 6) if total else 0.0

    try:
        top_rows = con.execute(
            f"SELECT {col} AS v, COUNT(*) AS c FROM {tbl} WHERE {col} IS NOT NULL "
            f"GROUP BY 1 ORDER BY c DESC, v ASC LIMIT 5"
        ).fetchall()
    except Exception:  # noqa: BLE001 - 值不可排序时退化为仅按频次
        top_rows = con.execute(
            f"SELECT {col} AS v, COUNT(*) AS c FROM {tbl} WHERE {col} IS NOT NULL "
            f"GROUP BY 1 ORDER BY c DESC LIMIT 5"
        ).fetchall()

    try:
        sample_rows = con.execute(
            f"SELECT DISTINCT {col} FROM {tbl} WHERE {col} IS NOT NULL ORDER BY 1 LIMIT 5"
        ).fetchall()
    except Exception:  # noqa: BLE001
        sample_rows = con.execute(
            f"SELECT DISTINCT {col} FROM {tbl} WHERE {col} IS NOT NULL LIMIT 5"
        ).fetchall()

    return {
        "name": column_name,
        "type": data_type,
        "ordinal": int(ordinal),
        "nullable": bool(nullable),
        "null_count": null_count,
        "null_rate": null_rate,
        "distinct_count": distinct_count,
        "min": _to_jsonable(mn),
        "max": _to_jsonable(mx),
        "top_values": [{"value": _to_jsonable(r[0]), "count": int(r[1])} for r in top_rows],
        "sample_values": [_to_jsonable(r[0]) for r in sample_rows],
    }


def _write_profile_metadata(
    table: str,
    source: str,
    total_rows: int,
    profiles: list[dict[str, Any]],
    profiled_at: str,
) -> None:
    with storage.meta_conn() as con:
        if source == "demo":
            ds_row = con.execute(
                "SELECT id FROM datasources WHERE type = 'duckdb_demo' ORDER BY id LIMIT 1"
            ).fetchone()
            if ds_row is None:
                cur = con.execute(
                    "INSERT INTO datasources "
                    "(type, name, path, table_name, status, config_json, created_at) "
                    "VALUES ('duckdb_demo', ?, ?, NULL, 'connected', ?, ?)",
                    (
                        "内置演示库（政务合成数据）",
                        config.rel_path(config.DEMO_DB_PATH),
                        json.dumps({"disclaimer": "全部为合成数据"}, ensure_ascii=False),
                        profiled_at,
                    ),
                )
                ds_id = int(cur.lastrowid)
            else:
                ds_id = int(ds_row["id"])
        else:
            ds_row = con.execute(
                "SELECT id FROM datasources WHERE type = 'csv_upload' AND table_name = ? "
                "ORDER BY id DESC LIMIT 1",
                [table],
            ).fetchone()
            if ds_row is None:
                cur = con.execute(
                    "INSERT INTO datasources "
                    "(type, name, path, table_name, status, config_json, created_at) "
                    "VALUES ('csv_upload', ?, NULL, ?, 'connected', '{}', ?)",
                    (table, table, profiled_at),
                )
                ds_id = int(cur.lastrowid)
            else:
                ds_id = int(ds_row["id"])

        description = TABLE_DESCRIPTIONS.get(table) or (
            f"CSV 上传表（{table}）" if source == "upload" else ""
        )
        trow = con.execute(
            "SELECT id FROM tables WHERE datasource_id = ? AND table_name = ?",
            [ds_id, table],
        ).fetchone()
        if trow is None:
            cur = con.execute(
                "INSERT INTO tables "
                "(datasource_id, table_name, row_count, column_count, description, "
                " profile_updated_at, created_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
                (
                    ds_id,
                    table,
                    total_rows,
                    len(profiles),
                    description,
                    profiled_at,
                    profiled_at,
                ),
            )
            table_id = int(cur.lastrowid)
        else:
            table_id = int(trow["id"])
            con.execute(
                "UPDATE tables SET row_count = ?, column_count = ?, "
                "description = COALESCE(NULLIF(description, ''), ?), profile_updated_at = ? "
                "WHERE id = ?",
                (total_rows, len(profiles), description, profiled_at, table_id),
            )

        for p in profiles:
            prof_json = json.dumps(
                {
                    k: p[k]
                    for k in (
                        "null_count",
                        "null_rate",
                        "distinct_count",
                        "min",
                        "max",
                        "top_values",
                        "sample_values",
                    )
                },
                ensure_ascii=False,
            )
            crow = con.execute(
                "SELECT id FROM columns WHERE table_id = ? AND column_name = ?",
                [table_id, p["name"]],
            ).fetchone()
            if crow is None:
                con.execute(
                    "INSERT INTO columns "
                    "(table_id, column_name, ordinal, data_type, nullable, profile_json, updated_at) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?)",
                    (
                        table_id,
                        p["name"],
                        p["ordinal"],
                        p["type"],
                        1 if p["nullable"] else 0,
                        prof_json,
                        profiled_at,
                    ),
                )
            else:
                con.execute(
                    "UPDATE columns SET ordinal = ?, data_type = ?, nullable = ?, "
                    "profile_json = ?, updated_at = ? WHERE id = ?",
                    (
                        p["ordinal"],
                        p["type"],
                        1 if p["nullable"] else 0,
                        prof_json,
                        profiled_at,
                        int(crow["id"]),
                    ),
                )


def profile_table(table: str) -> dict[str, Any]:
    """实时计算表字段画像并写回 tables/columns 元数据缓存。"""
    if not isinstance(table, str) or not table.strip():
        raise _api_error("TABLE_NOT_FOUND", "表不存在：空表名", 404)
    table = table.strip()
    con = _open_demo(read_only=True)
    try:
        exists = con.execute(
            "SELECT 1 FROM duckdb_tables() WHERE schema_name = 'main' AND table_name = ?",
            [table],
        ).fetchone()
        if exists is None or table == "demo_meta":
            raise _api_error("TABLE_NOT_FOUND", f"表不存在：{table}", 404)
        col_rows = con.execute(
            "SELECT column_name, data_type, is_nullable, column_index FROM duckdb_columns() "
            "WHERE schema_name = 'main' AND table_name = ? ORDER BY column_index",
            [table],
        ).fetchall()
        total_rows = int(
            con.execute(f"SELECT COUNT(*) FROM {_q_ident(table)}").fetchone()[0] or 0
        )
        profiles = [
            _profile_column(con, table, r[0], r[1], bool(r[2]), int(r[3]), total_rows)
            for r in col_rows
        ]
        as_of_date: str | None = None
        try:
            meta_row = con.execute(
                "SELECT value FROM demo_meta WHERE key = 'as_of_date'"
            ).fetchone()
            if meta_row is not None:
                as_of_date = meta_row[0]
        except Exception:  # noqa: BLE001 - demo_meta 缺失时 as_of_date 为 null
            as_of_date = None
    finally:
        con.close()

    source = "demo" if table in config.DEMO_TABLES else "upload"
    profiled_at = storage.now_iso()
    _write_profile_metadata(table, source, total_rows, profiles, profiled_at)

    return {
        "table": table,
        "row_count": total_rows,
        "column_count": len(profiles),
        "source": source,
        "profiled_at": profiled_at,
        "as_of_date": as_of_date,
        "columns": profiles,
    }
