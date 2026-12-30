"""口径目录读取：SQLite metrics 表（仅 active）+ 术语表（data/seed_metrics.json）。

- `_ensure_metrics_seeded()`：幂等确保 metrics 表有种子口径（优先调用 B2 的
  app.metrics.service.ensure_seed_metrics；B2 暂不可用时回退自行从 seed_metrics.json 导入）。
- metrics DDL 未单独存 base_table/base_joins 列：优先从 metric_versions 最新快照读取，
  其次按种子口径兜底，最后从 source_tables/dimensions.joins 推导。
"""
from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from typing import Any

from .. import config, storage


# ---------------------------------------------------------------------------
# 种子数据文件
# ---------------------------------------------------------------------------
def _load_seed_doc() -> dict[str, Any]:
    try:
        doc = json.loads(Path(config.SEED_METRICS_PATH).read_text(encoding="utf-8"))
        return doc if isinstance(doc, dict) else {}
    except Exception:
        return {}


def load_glossary() -> list[dict[str, Any]]:
    """术语表（glossary 不落 SQLite，直接从 seed_metrics.json 读取）。"""
    doc = _load_seed_doc()
    items = doc.get("glossary") or []
    return [g for g in items if isinstance(g, dict)]


def _seed_metrics_list() -> list[dict[str, Any]]:
    doc = _load_seed_doc()
    items = doc.get("metrics") or []
    return [m for m in items if isinstance(m, dict) and m.get("id")]


# ---------------------------------------------------------------------------
# 种子化（幂等）
# ---------------------------------------------------------------------------
def _table_exists(con: sqlite3.Connection, name: str) -> bool:
    row = con.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?", (name,)
    ).fetchone()
    return row is not None


def _metric_count() -> int:
    con = storage.get_meta_conn()
    try:
        if not _table_exists(con, "metrics"):
            return -1
        return int(con.execute("SELECT COUNT(*) FROM metrics").fetchone()[0])
    finally:
        con.close()


def _seed_metrics_fallback() -> None:
    """回退种子化：仅在 metrics 表为空时从 data/seed_metrics.json 导入。"""
    now = storage.now_iso()
    con = storage.get_meta_conn()
    try:
        if not _table_exists(con, "metrics"):
            con.close()
            storage.init_meta_db()
            con = storage.get_meta_conn()
        existing = int(con.execute("SELECT COUNT(*) FROM metrics").fetchone()[0])
        if existing > 0:
            return
        for m in _seed_metrics_list():
            version = int(m.get("version") or 1)
            con.execute(
                "INSERT OR IGNORE INTO metrics ("
                "id, name, aliases_json, definition, dimensions_json, filters_json, "
                "time_field, formula, source_sql, source_tables_json, owner, status, unit, "
                "is_additive, precision, current_version, change_note, created_at, updated_at"
                ") VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (
                    m["id"],
                    m.get("name") or m["id"],
                    json.dumps(m.get("aliases") or [], ensure_ascii=False),
                    m.get("definition") or "",
                    json.dumps(m.get("dimensions") or [], ensure_ascii=False),
                    json.dumps(m.get("filters") or [], ensure_ascii=False),
                    m.get("time_field"),
                    m.get("formula"),
                    m.get("source_sql") or "",
                    json.dumps(m.get("source_tables") or [], ensure_ascii=False),
                    m.get("owner") or "system",
                    m.get("status") or "active",
                    m.get("unit"),
                    m.get("is_additive") if m.get("is_additive") is not None else True,
                    m.get("precision") if m.get("precision") is not None else 0,
                    version,
                    m.get("change_note") or "种子口径",
                    now,
                    now,
                ),
            )
            snapshot = {
                "id": m["id"],
                "name": m.get("name"),
                "aliases": m.get("aliases") or [],
                "definition": m.get("definition") or "",
                "base_table": m.get("base_table"),
                "base_joins": m.get("base_joins") or [],
                "dimensions": m.get("dimensions") or [],
                "filters": m.get("filters") or [],
                "time_field": m.get("time_field"),
                "formula": m.get("formula"),
                "source_sql": m.get("source_sql") or "",
                "source_tables": m.get("source_tables") or [],
                "owner": m.get("owner") or "system",
                "status": m.get("status") or "active",
                "unit": m.get("unit"),
                "is_additive": m.get("is_additive"),
                "precision": m.get("precision"),
                "version": version,
                "change_note": "种子口径",
            }
            con.execute(
                "INSERT OR IGNORE INTO metric_versions "
                "(metric_id, version, snapshot_json, change_note, created_by, created_at) "
                "VALUES (?,?,?,?,?,?)",
                (
                    m["id"],
                    version,
                    json.dumps(snapshot, ensure_ascii=False),
                    "种子口径",
                    "seed",
                    now,
                ),
            )
        con.commit()
    except Exception:
        con.rollback()
        raise
    finally:
        con.close()


def ensure_metrics_seeded() -> None:
    """幂等确保 metrics 表存在且已导入种子口径（只在表为空时导入）。"""
    count = _metric_count()
    if count < 0:
        # metrics 表还不存在（未初始化元数据库）
        storage.init_meta_db()
        count = _metric_count()
    if count > 0:
        return

    # 优先调用 B2 提供的幂等种子函数
    b2_seed = None
    try:
        from ..metrics.service import ensure_seed_metrics as b2_seed  # type: ignore
    except Exception:
        b2_seed = None
    if b2_seed is not None:
        try:
            b2_seed()
        except Exception:
            pass
        if _metric_count() > 0:
            return

    # 回退：自行导入种子口径
    _seed_metrics_fallback()


# ---------------------------------------------------------------------------
# 读取 metrics 表 → 完整 Metric 对象（§5.1.1）
# ---------------------------------------------------------------------------
def _load_seed_metric_map() -> dict[str, dict[str, Any]]:
    return {m["id"]: m for m in _seed_metrics_list()}


def _latest_snapshots(con: sqlite3.Connection, metric_ids: list[str]) -> dict[str, dict[str, Any]]:
    out: dict[str, dict[str, Any]] = {}
    if not metric_ids or not _table_exists(con, "metric_versions"):
        return out
    for mid in metric_ids:
        try:
            row = con.execute(
                "SELECT snapshot_json FROM metric_versions WHERE metric_id = ? "
                "ORDER BY version DESC LIMIT 1",
                (mid,),
            ).fetchone()
        except Exception:
            continue
        if row is None:
            continue
        try:
            snap = json.loads(row["snapshot_json"] or "{}")
        except Exception:
            continue
        if isinstance(snap, dict):
            out[mid] = snap
    return out


def _resolve_base_table_and_joins(
    *,
    metric_id: str,
    time_field: str | None,
    source_tables: list[str],
    dimensions: list[dict[str, Any]],
    snapshot: dict[str, Any] | None,
    seed_metric: dict[str, Any] | None,
    db_base_table: Any = None,
    db_base_joins_raw: Any = None,
) -> tuple[str | None, list[dict[str, str]]]:
    base_table: str | None = None
    base_joins: list[dict[str, str]] | None = None

    # 0) B2 幂等补齐的 metrics.base_table / metrics.base_joins_json 列（若存在）
    if isinstance(db_base_table, str) and db_base_table.strip():
        base_table = db_base_table.strip()
    if db_base_joins_raw is not None:
        try:
            parsed_joins = json.loads(db_base_joins_raw) if isinstance(db_base_joins_raw, str) else db_base_joins_raw
            if isinstance(parsed_joins, list):
                base_joins = [
                    j for j in parsed_joins
                    if isinstance(j, dict) and j.get("table") and j.get("on")
                ]
        except Exception:
            pass

    if isinstance(snapshot, dict):
        if not base_table and isinstance(snapshot.get("base_table"), str) and snapshot["base_table"].strip():
            base_table = snapshot["base_table"].strip()
        if base_joins is None and isinstance(snapshot.get("base_joins"), list):
            base_joins = [
                j for j in snapshot["base_joins"]
                if isinstance(j, dict) and j.get("table") and j.get("on")
            ]

    if seed_metric:
        if not base_table and isinstance(seed_metric.get("base_table"), str):
            base_table = seed_metric["base_table"]
        if base_joins is None and isinstance(seed_metric.get("base_joins"), list):
            base_joins = [
                j for j in seed_metric["base_joins"]
                if isinstance(j, dict) and j.get("table") and j.get("on")
            ]

    if not base_table:
        if source_tables:
            base_table = source_tables[0]
        elif time_field and "." in time_field:
            base_table = time_field.split(".", 1)[0]

    if base_joins is None:
        dim_tables: set[str] = set()
        for d in dimensions:
            for j in d.get("joins") or []:
                t = j.get("table") if isinstance(j, dict) else None
                if isinstance(t, str) and t.startswith("dim_"):
                    dim_tables.add(t)
        joins: list[dict[str, str]] = []
        seen: set[str] = set()
        for d in dimensions:
            for j in d.get("joins") or []:
                if not isinstance(j, dict):
                    continue
                t = j.get("table")
                on = j.get("on")
                if not t or not on or t == base_table or t in seen or t in dim_tables:
                    continue
                seen.add(t)
                joins.append({"table": str(t), "on": str(on)})
        base_joins = joins

    return base_table, base_joins or []


def _row_to_metric(
    row: sqlite3.Row,
    *,
    snapshot: dict[str, Any] | None = None,
    seed_metric: dict[str, Any] | None = None,
) -> dict[str, Any]:
    def _json_list(raw: Any) -> list:
        try:
            val = json.loads(raw or "[]")
            return val if isinstance(val, list) else []
        except Exception:
            return []

    aliases = [str(a) for a in _json_list(row["aliases_json"]) if str(a).strip()]
    dimensions = [d for d in _json_list(row["dimensions_json"]) if isinstance(d, dict)]
    filters = [f for f in _json_list(row["filters_json"]) if isinstance(f, dict)]
    source_tables = [str(t) for t in _json_list(row["source_tables_json"])]

    row_keys = set(row.keys()) if hasattr(row, "keys") else set()
    db_base_table = row["base_table"] if "base_table" in row_keys else None
    db_base_joins_raw = row["base_joins_json"] if "base_joins_json" in row_keys else None

    base_table, base_joins = _resolve_base_table_and_joins(
        metric_id=row["id"],
        time_field=row["time_field"],
        source_tables=source_tables,
        dimensions=dimensions,
        snapshot=snapshot,
        seed_metric=seed_metric,
        db_base_table=db_base_table,
        db_base_joins_raw=db_base_joins_raw,
    )
    is_additive_raw = row["is_additive"]
    is_additive = None if is_additive_raw is None else bool(is_additive_raw)
    precision = row["precision"]
    if precision is not None:
        try:
            precision = int(precision)
        except (TypeError, ValueError):
            precision = None
    current_version = row["current_version"] or 1
    return {
        "id": row["id"],
        "name": row["name"],
        "aliases": aliases,
        "definition": row["definition"] or "",
        "base_table": base_table,
        "base_joins": base_joins,
        "dimensions": dimensions,
        "filters": filters,
        "time_field": row["time_field"],
        "formula": row["formula"] or "",
        "source_sql": row["source_sql"] or "",
        "source_tables": source_tables,
        "owner": row["owner"] or "owner",
        "status": row["status"],
        "unit": row["unit"],
        "is_additive": is_additive,
        "precision": precision,
        "version": int(current_version),
        "change_note": row["change_note"],
        "created_at": row["created_at"],
        "updated_at": row["updated_at"],
    }


def load_all_metrics() -> dict[str, dict[str, Any]]:
    """读取全部口径（含 draft/disabled）→ {id: Metric}，ID 升序。"""
    ensure_metrics_seeded()
    seed_map = _load_seed_metric_map()
    con = storage.get_meta_conn()
    try:
        if not _table_exists(con, "metrics"):
            return {}
        rows = con.execute("SELECT * FROM metrics ORDER BY id").fetchall()
        snapshots = _latest_snapshots(con, [r["id"] for r in rows])
        result: dict[str, dict[str, Any]] = {}
        for row in rows:
            result[row["id"]] = _row_to_metric(
                row,
                snapshot=snapshots.get(row["id"]),
                seed_metric=seed_map.get(row["id"]),
            )
        return result
    finally:
        con.close()


def load_active_metrics() -> list[dict[str, Any]]:
    """仅 active 口径列表（ID 升序）。"""
    all_metrics = load_all_metrics()
    return [m for m in all_metrics.values() if m.get("status") == "active"]


def load_metric_cards(metric_ids: list[str]) -> list[dict[str, Any]]:
    """按给定顺序返回 active 口径卡片（不存在/非 active 跳过）。"""
    if not metric_ids:
        return []
    all_metrics = load_all_metrics()
    cards: list[dict[str, Any]] = []
    for mid in metric_ids:
        m = all_metrics.get(mid)
        if m and m.get("status") == "active":
            cards.append(m)
    return cards


# 任务约定的内部辅助别名
_ensure_metrics_seeded = ensure_metrics_seeded
