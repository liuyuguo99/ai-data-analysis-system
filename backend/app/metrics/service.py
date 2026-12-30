"""口径中心服务层（B2）。

契约：docs/CONTRACT.md §3.2（版本号规则）、§4.3（口径中心接口）、§5.1（Metric 结构）、
§8.2（seed_metrics.json 格式）。

对外常用函数（B3/B4/B5 可直接复用）：
- ensure_seed_metrics(con=None) -> int     首次 metrics 为空时导入 13 条种子口径（幂等）
- list_metrics(con, status=None, q=None, limit=100, offset=0) -> {"items", "total"}
- get_metric(metric_id, con=None) -> dict  不存在抛 ApiError(METRIC_NOT_FOUND, 404)
- get_metric_or_none(metric_id, con=None) -> dict | None
- list_active_metrics(con=None) -> list[dict]

注意（契约缺口的最小实现）：CONTRACT §3.1 的 metrics DDL 缺少 base_table / base_joins 列，
而 §5.1.1 Metric、§3.2 快照与 data/seed_metrics.json 均包含这两个字段。
本模块在 ensure_metric_schema() 中幂等执行：
    ALTER TABLE metrics ADD COLUMN base_table TEXT;
    ALTER TABLE metrics ADD COLUMN base_joins_json TEXT NOT NULL DEFAULT '[]';
每次口径服务调用入口都会调用 ensure_metric_schema()，B3/B5 通过 ensure_seed_metrics(con)
或本模块公开函数访问时列会自动补齐；详见 docs/CONTRACT.md。
"""
from __future__ import annotations

import json
import secrets
import sqlite3
from contextlib import contextmanager
from typing import Any, Iterator

from .. import config, storage
from ..api.errors import ApiError
from . import llm_polish, sql_parser, validation

# 快照字段顺序与 CONTRACT §3.2 一致（另追加 version/change_note）
_SNAPSHOT_FIELDS = [
    "id", "name", "aliases", "definition", "base_table", "base_joins", "dimensions", "filters",
    "time_field", "formula", "source_sql", "source_tables", "owner", "status", "unit",
    "is_additive", "precision",
]

_EDITABLE_FIELDS = list(validation.EDITABLE_FIELDS)


# ---------------------------------------------------------------------------
# 连接 / schema 兼容
# ---------------------------------------------------------------------------
def ensure_metric_schema(con: sqlite3.Connection) -> None:
    """确保 metrics 表存在，并以 ALTER TABLE 幂等补齐 base_table / base_joins_json 列。"""
    row = con.execute(
        "SELECT name FROM sqlite_master WHERE type = 'table' AND name = 'metrics'"
    ).fetchone()
    if row is None:
        con.executescript(storage.META_SCHEMA_SQL)
    cols = {r[1] for r in con.execute("PRAGMA table_info(metrics)").fetchall()}
    if "base_table" not in cols:
        con.execute("ALTER TABLE metrics ADD COLUMN base_table TEXT")
    if "base_joins_json" not in cols:
        con.execute("ALTER TABLE metrics ADD COLUMN base_joins_json TEXT NOT NULL DEFAULT '[]'")


@contextmanager
def _atomic(con: sqlite3.Connection, name: str) -> Iterator[None]:
    """保存点事务包装：成功 release，异常回滚到保存点后原样抛出。"""
    con.execute(f"SAVEPOINT {name}")
    try:
        yield
    except Exception:
        try:
            con.execute(f"ROLLBACK TO SAVEPOINT {name}")
            con.execute(f"RELEASE SAVEPOINT {name}")
        except sqlite3.Error:
            pass
        raise
    else:
        con.execute(f"RELEASE SAVEPOINT {name}")


def _json_load(text: Any, default: Any) -> Any:
    if text is None or text == "":
        return default
    try:
        return json.loads(text)
    except Exception:  # noqa: BLE001
        return default


def _row_to_metric(row: sqlite3.Row) -> dict[str, Any]:
    aliases = _json_load(row["aliases_json"], [])
    base_joins = _json_load(row["base_joins_json"], [])
    dimensions = _json_load(row["dimensions_json"], [])
    filters = _json_load(row["filters_json"], [])
    source_tables = _json_load(row["source_tables_json"], [])
    return {
        "id": row["id"],
        "name": row["name"],
        "aliases": aliases if isinstance(aliases, list) else [],
        "definition": row["definition"] or "",
        "base_table": row["base_table"] if row["base_table"] is not None else "",
        "base_joins": base_joins if isinstance(base_joins, list) else [],
        "dimensions": dimensions if isinstance(dimensions, list) else [],
        "filters": filters if isinstance(filters, list) else [],
        "time_field": row["time_field"],
        "formula": row["formula"] or "",
        "source_sql": row["source_sql"] or "",
        "source_tables": source_tables if isinstance(source_tables, list) else [],
        "owner": row["owner"],
        "status": row["status"],
        "unit": row["unit"] if row["unit"] is not None else "",
        "is_additive": bool(row["is_additive"]) if row["is_additive"] is not None else None,
        "precision": int(row["precision"]) if row["precision"] is not None else 0,
        "version": int(row["current_version"]),
        "change_note": row["change_note"] or "",
        "created_at": row["created_at"],
        "updated_at": row["updated_at"],
    }


def _make_snapshot(metric: dict[str, Any]) -> dict[str, Any]:
    snap = {k: metric.get(k) for k in _SNAPSHOT_FIELDS}
    snap["version"] = int(metric["version"])
    snap["change_note"] = metric.get("change_note") or ""
    return snap


def _insert_metric(con: sqlite3.Connection, m: dict[str, Any]) -> None:
    con.execute(
        "INSERT INTO metrics ("
        "id, name, aliases_json, definition, base_table, base_joins_json, dimensions_json, "
        "filters_json, time_field, formula, source_sql, source_tables_json, owner, status, "
        "unit, is_additive, precision, current_version, change_note, created_at, updated_at"
        ") VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (
            m["id"], m["name"], json.dumps(m.get("aliases") or [], ensure_ascii=False),
            m.get("definition") or "", m.get("base_table") or "",
            json.dumps(m.get("base_joins") or [], ensure_ascii=False),
            json.dumps(m.get("dimensions") or [], ensure_ascii=False),
            json.dumps(m.get("filters") or [], ensure_ascii=False),
            m.get("time_field"), m.get("formula"), m.get("source_sql") or "",
            json.dumps(m.get("source_tables") or [], ensure_ascii=False),
            m.get("owner") or "owner", m.get("status") or "draft",
            m.get("unit") if m.get("unit") is not None else "",
            (1 if m.get("is_additive") else 0) if m.get("is_additive") is not None else None,
            m.get("precision") if m.get("precision") is not None else 0,
            int(m.get("version") or 1), m.get("change_note"),
            m["created_at"], m["updated_at"],
        ),
    )


def _update_metric(con: sqlite3.Connection, m: dict[str, Any]) -> None:
    con.execute(
        "UPDATE metrics SET name = ?, aliases_json = ?, definition = ?, base_table = ?, "
        "base_joins_json = ?, dimensions_json = ?, filters_json = ?, time_field = ?, formula = ?, "
        "source_sql = ?, source_tables_json = ?, owner = ?, status = ?, unit = ?, is_additive = ?, "
        "precision = ?, current_version = ?, change_note = ?, updated_at = ? WHERE id = ?",
        (
            m["name"], json.dumps(m.get("aliases") or [], ensure_ascii=False),
            m.get("definition") or "", m.get("base_table") or "",
            json.dumps(m.get("base_joins") or [], ensure_ascii=False),
            json.dumps(m.get("dimensions") or [], ensure_ascii=False),
            json.dumps(m.get("filters") or [], ensure_ascii=False),
            m.get("time_field"), m.get("formula"), m.get("source_sql") or "",
            json.dumps(m.get("source_tables") or [], ensure_ascii=False),
            m.get("owner") or "owner", m.get("status") or "draft",
            m.get("unit") if m.get("unit") is not None else "",
            (1 if m.get("is_additive") else 0) if m.get("is_additive") is not None else None,
            m.get("precision") if m.get("precision") is not None else 0,
            int(m.get("version") or 1), m.get("change_note"), m.get("updated_at"), m["id"],
        ),
    )


def _write_version(con: sqlite3.Connection, m: dict[str, Any], created_by: str = "local_user") -> None:
    snap = _make_snapshot(m)
    con.execute(
        "INSERT INTO metric_versions (metric_id, version, snapshot_json, change_note, created_by, created_at) "
        "VALUES (?, ?, ?, ?, ?, ?)",
        (
            m["id"], int(m["version"]), json.dumps(snap, ensure_ascii=False),
            m.get("change_note") or "", created_by, m.get("updated_at") or m.get("created_at"),
        ),
    )


def _generate_metric_id(con: sqlite3.Connection) -> str:
    for _ in range(100):
        mid = "m_" + secrets.token_hex(4)
        if con.execute("SELECT 1 FROM metrics WHERE id = ?", (mid,)).fetchone() is None:
            return mid
    raise ApiError("INTERNAL_ERROR", "无法生成唯一的口径 ID", 500)


def _ensure_name_unique(con: sqlite3.Connection, name: str, exclude_id: str | None = None) -> None:
    needle = name.strip().casefold()
    rows = con.execute("SELECT id, name FROM metrics").fetchall()
    for row in rows:
        rid = row[0]
        rname = row[1]
        if exclude_id is not None and rid == exclude_id:
            continue
        if str(rname or "").strip().casefold() == needle:
            raise ApiError("METRIC_NAME_EXISTS", f"口径名称已存在：{name}", 409)


def _fetch_metric(con: sqlite3.Connection, metric_id: str) -> dict[str, Any]:
    row = con.execute("SELECT * FROM metrics WHERE id = ?", (metric_id,)).fetchone()
    if row is None:
        raise ApiError("METRIC_NOT_FOUND", f"口径不存在：{metric_id}", 404)
    return _row_to_metric(row)


# ---------------------------------------------------------------------------
# 种子口径导入
# ---------------------------------------------------------------------------
def _load_seed_metrics() -> list[dict[str, Any]]:
    path = config.SEED_METRICS_PATH
    try:
        doc = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return []
    except Exception as exc:  # noqa: BLE001
        raise ApiError("INTERNAL_ERROR", f"读取种子口径文件失败：{exc}", 500)
    if not isinstance(doc, dict):
        return []
    metrics = doc.get("metrics")
    return metrics if isinstance(metrics, list) else []


def ensure_seed_metrics(con: sqlite3.Connection | None = None) -> int:
    """metrics 表为空时从 data/seed_metrics.json 导入种子口径（幂等，返回本次导入条数）。

    - 保留种子 id / name / aliases / definition / base_table / base_joins / dimensions /
      filters / time_field / formula / source_sql / source_tables / owner / unit /
      is_additive / precision；
    - 强制 status="active"、version(current_version)=1、change_note="种子口径"；
    - 同时写入 metric_versions 初始 v1 快照（created_by="seed"）。
    - con 为 None 时自行打开元数据库并提交；传入 con 时在调用连接上执行并在成功后提交。
    """
    if con is None:
        with storage.meta_conn() as own:
            return _ensure_seed_metrics(own)
    return _ensure_seed_metrics(con)


def _ensure_seed_metrics(con: sqlite3.Connection) -> int:
    ensure_metric_schema(con)
    count_row = con.execute("SELECT COUNT(*) FROM metrics").fetchone()
    if count_row is not None and int(count_row[0]) > 0:
        return 0
    seeds = _load_seed_metrics()
    if not seeds:
        return 0
    now = storage.now_iso()
    inserted = 0
    try:
        for raw in seeds:
            if not isinstance(raw, dict):
                continue
            mid = str(raw.get("id") or "").strip()
            name = str(raw.get("name") or "").strip()
            if not mid or not name:
                continue
            if con.execute("SELECT 1 FROM metrics WHERE id = ?", (mid,)).fetchone() is not None:
                continue
            raw_additive = raw.get("is_additive")
            raw_precision = raw.get("precision")
            m = {
                "id": mid,
                "name": name,
                "aliases": raw.get("aliases") or [],
                "definition": raw.get("definition") or "",
                "base_table": raw.get("base_table") or "",
                "base_joins": raw.get("base_joins") or [],
                "dimensions": raw.get("dimensions") or [],
                "filters": raw.get("filters") or [],
                "time_field": raw.get("time_field"),
                "formula": raw.get("formula"),
                "source_sql": raw.get("source_sql") or "",
                "source_tables": raw.get("source_tables") or [],
                "owner": raw.get("owner") or "system",
                "status": "active",
                "unit": raw.get("unit") if raw.get("unit") is not None else "",
                "is_additive": bool(raw_additive) if raw_additive is not None else True,
                "precision": int(raw_precision) if raw_precision is not None else 0,
                "version": 1,
                "change_note": "种子口径",
                "created_at": now,
                "updated_at": now,
            }
            _insert_metric(con, m)
            _write_version(con, m, created_by="seed")
            inserted += 1
        con.commit()
    except Exception:
        con.rollback()
        raise
    return inserted


# ---------------------------------------------------------------------------
# 查询
# ---------------------------------------------------------------------------
def list_metrics(
    con: sqlite3.Connection,
    *,
    status: str | None = None,
    q: str | None = None,
    limit: int = 100,
    offset: int = 0,
) -> dict[str, Any]:
    ensure_metric_schema(con)
    if status is not None and status != "":
        if status not in validation.METRIC_STATUSES:
            raise ApiError("VALIDATION_ERROR", "status 必须为 draft|active|disabled 之一", 422)
    try:
        limit_i = int(limit)
    except (TypeError, ValueError):
        raise ApiError("VALIDATION_ERROR", "limit 必须为整数", 422)
    try:
        offset_i = int(offset)
    except (TypeError, ValueError):
        raise ApiError("VALIDATION_ERROR", "offset 必须为整数", 422)
    limit_i = max(1, min(limit_i, 200))
    offset_i = max(0, offset_i)

    rows = con.execute("SELECT * FROM metrics ORDER BY id ASC").fetchall()
    items = [_row_to_metric(r) for r in rows]
    if status:
        items = [m for m in items if m["status"] == status]
    if q is not None and q.strip():
        needle = q.strip().casefold()

        def _match(m: dict[str, Any]) -> bool:
            if needle in str(m["name"]).casefold():
                return True
            if any(needle in str(a).casefold() for a in m["aliases"]):
                return True
            if needle in str(m["definition"]).casefold():
                return True
            return False

        items = [m for m in items if _match(m)]
    total = len(items)
    return {"items": items[offset_i: offset_i + limit_i], "total": total}


def get_metric(metric_id: str, con: sqlite3.Connection | None = None) -> dict[str, Any]:
    def _do(c: sqlite3.Connection) -> dict[str, Any]:
        ensure_metric_schema(c)
        return _fetch_metric(c, metric_id)

    if con is None:
        with storage.meta_conn() as c:
            return _do(c)
    return _do(con)


def get_metric_or_none(metric_id: str, con: sqlite3.Connection | None = None) -> dict[str, Any] | None:
    def _do(c: sqlite3.Connection) -> dict[str, Any] | None:
        ensure_metric_schema(c)
        row = c.execute("SELECT * FROM metrics WHERE id = ?", (metric_id,)).fetchone()
        return _row_to_metric(row) if row is not None else None

    if con is None:
        with storage.meta_conn() as c:
            return _do(c)
    return _do(con)


def list_active_metrics(con: sqlite3.Connection | None = None) -> list[dict[str, Any]]:
    def _do(c: sqlite3.Connection) -> list[dict[str, Any]]:
        ensure_metric_schema(c)
        rows = c.execute("SELECT * FROM metrics WHERE status = 'active' ORDER BY id ASC").fetchall()
        return [_row_to_metric(r) for r in rows]

    if con is None:
        with storage.meta_conn() as c:
            return _do(c)
    return _do(con)


def list_versions(metric_id: str, con: sqlite3.Connection) -> dict[str, Any]:
    ensure_metric_schema(con)
    _fetch_metric(con, metric_id)
    rows = con.execute(
        "SELECT metric_id, version, snapshot_json, change_note, created_by, created_at "
        "FROM metric_versions WHERE metric_id = ? ORDER BY version DESC",
        (metric_id,),
    ).fetchall()
    items: list[dict[str, Any]] = []
    for r in rows:
        snap = _json_load(r["snapshot_json"], {})
        items.append({
            "metric_id": r["metric_id"],
            "version": int(r["version"]),
            "snapshot": snap if isinstance(snap, dict) else {},
            "change_note": r["change_note"] or "",
            "created_by": r["created_by"],
            "created_at": r["created_at"],
        })
    return {"items": items, "total": len(items)}


# ---------------------------------------------------------------------------
# 新建 / 更新 / 删除
# ---------------------------------------------------------------------------
def _resolve_new_metric_id(raw_id: Any, con: sqlite3.Connection) -> str:
    rid = validation.validate_metric_id(raw_id)
    if not rid:
        return _generate_metric_id(con)
    if con.execute("SELECT 1 FROM metrics WHERE id = ?", (rid,)).fetchone() is not None:
        raise ApiError("METRIC_ID_EXISTS", f"口径 ID 已存在：{rid}", 409)
    return rid


def create_metric(
    payload: dict[str, Any],
    *,
    con: sqlite3.Connection,
    default_status: str = "draft",
    require_confirm: bool = True,
    default_change_note: str = "新建口径",
) -> dict[str, Any]:
    ensure_metric_schema(con)
    schema = validation.load_db_schema()
    normalized = validation.validate_metric_fields(payload, schema)

    status_raw = payload.get("status")
    if status_raw is None or (isinstance(status_raw, str) and not status_raw.strip()):
        status = default_status
    else:
        if not isinstance(status_raw, str):
            raise ApiError("INVALID_METRIC", "status 必须为 draft 或 active", 400)
        status = status_raw.strip()
        if status not in validation.CREATE_STATUSES:
            raise ApiError("INVALID_METRIC", "status 必须为 draft 或 active", 400)
    if require_confirm and status == "active" and payload.get("confirmed") is not True:
        raise ApiError("CONFIRM_REQUIRED", "新建口径为 active 时必须传 confirmed=true 表示人工确认", 400)

    mid = _resolve_new_metric_id(payload.get("id"), con)
    _ensure_name_unique(con, normalized["name"], exclude_id=None)
    change_note = validation.normalize_change_note(payload.get("change_note"), default_change_note)
    now = storage.now_iso()
    metric: dict[str, Any] = {
        "id": mid,
        **normalized,
        "status": status,
        "version": 1,
        "change_note": change_note,
        "created_at": now,
        "updated_at": now,
    }
    with _atomic(con, "sp_create_metric"):
        _insert_metric(con, metric)
        _write_version(con, metric, created_by="local_user")
    return metric


def update_metric(
    metric_id: str,
    payload: dict[str, Any],
    fields_set: set[str] | frozenset[str],
    *,
    con: sqlite3.Connection,
) -> dict[str, Any]:
    ensure_metric_schema(con)
    existing = _fetch_metric(con, metric_id)
    schema = validation.load_db_schema()
    raw: dict[str, Any] = {k: existing.get(k) for k in _EDITABLE_FIELDS}
    for key in _EDITABLE_FIELDS:
        if key in fields_set:
            raw[key] = payload.get(key)
    normalized = validation.validate_metric_fields(raw, schema)
    _ensure_name_unique(con, normalized["name"], exclude_id=metric_id)
    note_raw = payload.get("change_note") if "change_note" in fields_set else None
    change_note = validation.normalize_change_note(note_raw, "更新口径")
    new_version = int(existing["version"]) + 1
    now = storage.now_iso()
    updated: dict[str, Any] = {
        **existing,
        **normalized,
        "status": existing["status"],
        "version": new_version,
        "change_note": change_note,
        "created_at": existing["created_at"],
        "updated_at": now,
    }
    with _atomic(con, "sp_update_metric"):
        _update_metric(con, updated)
        _write_version(con, updated, created_by="local_user")
    return updated


def delete_metric(metric_id: str, con: sqlite3.Connection) -> dict[str, Any]:
    ensure_metric_schema(con)
    _fetch_metric(con, metric_id)
    with _atomic(con, "sp_delete_metric"):
        con.execute("DELETE FROM metric_versions WHERE metric_id = ?", (metric_id,))
        con.execute("DELETE FROM metrics WHERE id = ?", (metric_id,))
    return {"deleted": True, "id": metric_id}


# ---------------------------------------------------------------------------
# 回滚 / 启停
# ---------------------------------------------------------------------------
def rollback_metric(
    metric_id: str,
    version: Any,
    change_note: Any,
    con: sqlite3.Connection,
) -> dict[str, Any]:
    ensure_metric_schema(con)
    existing = _fetch_metric(con, metric_id)
    if isinstance(version, bool) or not isinstance(version, int):
        raise ApiError("VALIDATION_ERROR", "version 必须为整数", 422)
    row = con.execute(
        "SELECT snapshot_json FROM metric_versions WHERE metric_id = ? AND version = ?",
        (metric_id, version),
    ).fetchone()
    if row is None:
        raise ApiError("VERSION_NOT_FOUND", f"口径 {metric_id} 不存在版本 v{version}", 404)
    snap = _json_load(row["snapshot_json"], {})
    if not isinstance(snap, dict) or not snap:
        raise ApiError("VERSION_NOT_FOUND", f"口径 {metric_id} 的 v{version} 快照不存在或已损坏", 404)

    schema = validation.load_db_schema()
    raw: dict[str, Any] = {}
    for key in _EDITABLE_FIELDS:
        if key in snap:
            raw[key] = snap.get(key)
        else:
            raw[key] = existing.get(key)
    normalized = validation.validate_metric_fields(raw, schema)
    _ensure_name_unique(con, normalized["name"], exclude_id=metric_id)

    snap_status = snap.get("status")
    status = snap_status if snap_status in validation.METRIC_STATUSES else existing["status"]
    note = validation.normalize_change_note(change_note, f"回滚至 v{version}")
    new_version = int(existing["version"]) + 1
    now = storage.now_iso()
    restored: dict[str, Any] = {
        **existing,
        **normalized,
        "status": status,
        "version": new_version,
        "change_note": note,
        "created_at": existing["created_at"],
        "updated_at": now,
    }
    with _atomic(con, "sp_rollback_metric"):
        _update_metric(con, restored)
        _write_version(con, restored, created_by="local_user")
    return restored


def enable_metric(metric_id: str, con: sqlite3.Connection) -> dict[str, Any]:
    ensure_metric_schema(con)
    existing = _fetch_metric(con, metric_id)
    if existing["status"] == "active":
        return existing
    now = storage.now_iso()
    with _atomic(con, "sp_enable_metric"):
        con.execute("UPDATE metrics SET status = 'active', updated_at = ? WHERE id = ?", (now, metric_id))
    existing["status"] = "active"
    existing["updated_at"] = now
    return existing


def disable_metric(metric_id: str, con: sqlite3.Connection) -> dict[str, Any]:
    ensure_metric_schema(con)
    existing = _fetch_metric(con, metric_id)
    if existing["status"] == "disabled":
        return existing
    now = storage.now_iso()
    with _atomic(con, "sp_disable_metric"):
        con.execute("UPDATE metrics SET status = 'disabled', updated_at = ? WHERE id = ?", (now, metric_id))
    existing["status"] = "disabled"
    existing["updated_at"] = now
    return existing


# ---------------------------------------------------------------------------
# SQL 导入（草案）与确认入库
# ---------------------------------------------------------------------------
def import_sql(sql: Any, filename: Any, *, con: sqlite3.Connection) -> dict[str, Any]:
    ensure_metric_schema(con)
    if not isinstance(sql, str) or not sql.strip():
        raise ApiError("EMPTY_SQL", "sql 不能为空", 400)
    filename_str = filename.strip() if isinstance(filename, str) and filename.strip() else None
    raw_sql = sql.strip()

    schema: dict[str, set[str]] | None
    try:
        schema = validation.load_db_schema()
    except ApiError:
        schema = None

    parsed = sql_parser.parse_sql_script(raw_sql, filename=filename_str, schema=schema)
    drafts: list[dict[str, Any]] = parsed["drafts"]
    outer_warnings: list[str] = list(parsed["warnings"])
    skipped = int(parsed["skipped"])
    statements_total = int(parsed["statements_total"])
    if statements_total == 0:
        raise ApiError("EMPTY_SQL", "sql 中没有可解析的语句", 400)

    # 可选 LLM 润色：仅 provider != none 时懒加载；失败/格式错误回退规则草案
    settings = storage.get_llm_settings(con)
    provider_name = str(settings.get("provider") or "none").strip()
    if provider_name != "none" and drafts:
        llm_result = llm_polish.polish_drafts(drafts, settings, con=con)
        applied_ids = set(llm_result.get("applied_ids") or [])
        global_warnings = list(llm_result.get("global_warnings") or [])
        draft_warnings = llm_result.get("draft_warnings") or {}
        if global_warnings:
            for w in global_warnings:
                if w not in outer_warnings:
                    outer_warnings.append(w)
        for d in drafts:
            for w in draft_warnings.get(d["draft_id"], []):
                if w not in d["warnings"]:
                    d["warnings"].append(w)
        if applied_ids:
            for d in drafts:
                if d["draft_id"] in applied_ids:
                    d["parser"] = "rule+llm"
        else:
            for d in drafts:
                for w in global_warnings:
                    if w not in d["warnings"]:
                        d["warnings"].append(w)

    parser_name = "rule+llm" if any(d.get("parser") == "rule+llm" for d in drafts) else "rule"
    has_draft_warnings = any(bool(d.get("warnings")) for d in drafts)
    missing_fields = any(not d.get("formula") or not d.get("time_field") for d in drafts)
    if not drafts:
        parse_status = "failed"
    elif skipped > 0 or outer_warnings or has_draft_warnings or missing_fields:
        parse_status = "partial"
    else:
        parse_status = "ok"

    draft_json = json.dumps(
        {"drafts": drafts, "statements_total": statements_total, "warnings": outer_warnings},
        ensure_ascii=False,
    )
    now = storage.now_iso()
    with _atomic(con, "sp_import_sql"):
        cur = con.execute(
            "INSERT INTO sql_imports (filename, raw_sql, draft_json, parse_status, parser, "
            "warnings_json, confirmed_metric_ids_json, created_at, confirmed_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, NULL)",
            (
                filename_str, raw_sql, draft_json, parse_status, parser_name,
                json.dumps(outer_warnings, ensure_ascii=False), "[]", now,
            ),
        )
        import_id = int(cur.lastrowid)
    return {
        "import_id": import_id,
        "parse_status": parse_status,
        "parser": parser_name,
        "statements_total": statements_total,
        "drafts": drafts,
        "warnings": outer_warnings,
    }


def confirm_import(import_id: Any, metrics: Any, *, con: sqlite3.Connection) -> dict[str, Any]:
    ensure_metric_schema(con)
    row = con.execute("SELECT * FROM sql_imports WHERE id = ?", (import_id,)).fetchone()
    if row is None:
        raise ApiError("IMPORT_NOT_FOUND", f"导入记录不存在：{import_id}", 404)
    if not isinstance(metrics, list) or len(metrics) == 0:
        raise ApiError("EMPTY_CONFIRM", "确认入库的 metrics 不能为空", 400)

    schema = validation.load_db_schema()
    now = storage.now_iso()
    prepared: list[dict[str, Any]] = []
    batch_names: set[str] = set()
    batch_ids: set[str] = set()

    # 先整体校验（含批内/库内冲突），任一条失败则整批不落库
    for idx, item in enumerate(metrics):
        if not isinstance(item, dict):
            raise ApiError("INVALID_METRIC", f"metrics[{idx}] 必须为对象", 400)
        raw = dict(item)

        status_raw = raw.get("status")
        if status_raw is None or (isinstance(status_raw, str) and not status_raw.strip()):
            status = "active"
        else:
            if not isinstance(status_raw, str):
                raise ApiError("INVALID_METRIC", f"metrics[{idx}].status 必须为 draft 或 active", 400)
            status = status_raw.strip()
            if status not in validation.CREATE_STATUSES:
                raise ApiError("INVALID_METRIC", f"metrics[{idx}].status 必须为 draft 或 active", 400)

        normalized = validation.validate_metric_fields(raw, schema)

        raw_id = raw.get("id")
        if raw_id is None or (isinstance(raw_id, str) and not raw_id.strip()):
            mid = _generate_metric_id(con)
            while mid in batch_ids:
                mid = _generate_metric_id(con)
        else:
            if not isinstance(raw_id, str):
                raise ApiError("INVALID_METRIC", f"metrics[{idx}].id 必须为字符串", 400)
            mid = raw_id.strip()
            if not validation.ID_RE.fullmatch(mid):
                raise ApiError(
                    "INVALID_METRIC",
                    f"metrics[{idx}].id 格式非法：需匹配 ^[a-z][a-z0-9_]{{1,63}}$",
                    400,
                )
            if mid in batch_ids or con.execute("SELECT 1 FROM metrics WHERE id = ?", (mid,)).fetchone() is not None:
                raise ApiError("METRIC_ID_EXISTS", f"口径 ID 已存在：{mid}", 409)

        name_key = normalized["name"].strip().casefold()
        if name_key in batch_names:
            raise ApiError("METRIC_NAME_EXISTS", f"口径名称已存在：{normalized['name']}", 409)
        _ensure_name_unique(con, normalized["name"], exclude_id=None)
        batch_names.add(name_key)
        batch_ids.add(mid)

        change_note = validation.normalize_change_note(raw.get("change_note"), "新建口径")
        prepared.append({
            "id": mid,
            **normalized,
            "status": status,
            "version": 1,
            "change_note": change_note,
            "created_at": now,
            "updated_at": now,
        })

    created: list[dict[str, Any]] = []
    with _atomic(con, "sp_confirm_import"):
        for m in prepared:
            _insert_metric(con, m)
            _write_version(con, m, created_by="local_user")
            created.append(m)
        existing_ids = _json_load(row["confirmed_metric_ids_json"], [])
        if not isinstance(existing_ids, list):
            existing_ids = []
        for m in created:
            if m["id"] not in existing_ids:
                existing_ids.append(m["id"])
        confirmed_at = storage.now_iso()
        con.execute(
            "UPDATE sql_imports SET confirmed_metric_ids_json = ?, confirmed_at = ? WHERE id = ?",
            (json.dumps(existing_ids, ensure_ascii=False), confirmed_at, import_id),
        )
    return {"import_id": import_id, "created": created}
