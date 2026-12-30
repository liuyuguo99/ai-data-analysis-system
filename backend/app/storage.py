"""存储层：SQLite 元数据库（data/app.db）+ DuckDB 演示库（data/demo.duckdb）。

B0 负责：
- 目录确保（data/、data/uploads/、data/reports/）
- 按 docs/CONTRACT.md §3 建齐 SQLite 元数据表（IF NOT EXISTS）
- 种子化内置演示库数据源记录与默认设置
- 提供 DuckDB / SQLite 连接工厂

业务模块（B1~B4）直接复用这里的连接与表结构，不要另行建表（新增字段需更新 CONTRACT）。
"""
from __future__ import annotations

import json
import sqlite3
from contextlib import contextmanager
from datetime import datetime
from typing import Any, Iterator

import duckdb

from . import config

META_SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS datasources (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    type         TEXT NOT NULL CHECK (type IN ('duckdb_demo', 'csv_upload')),
    name         TEXT NOT NULL,
    path         TEXT,
    table_name   TEXT,
    status       TEXT NOT NULL DEFAULT 'connected',
    config_json  TEXT NOT NULL DEFAULT '{}',
    created_at   TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS tables (
    id                  INTEGER PRIMARY KEY AUTOINCREMENT,
    datasource_id       INTEGER NOT NULL REFERENCES datasources(id) ON DELETE CASCADE,
    table_name          TEXT NOT NULL,
    row_count           INTEGER NOT NULL DEFAULT 0,
    column_count        INTEGER NOT NULL DEFAULT 0,
    description         TEXT,
    profile_updated_at  TEXT,
    created_at          TEXT NOT NULL,
    UNIQUE (datasource_id, table_name)
);

CREATE TABLE IF NOT EXISTS columns (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    table_id      INTEGER NOT NULL REFERENCES tables(id) ON DELETE CASCADE,
    column_name   TEXT NOT NULL,
    ordinal       INTEGER NOT NULL,
    data_type     TEXT NOT NULL,
    nullable      INTEGER NOT NULL DEFAULT 1,
    profile_json  TEXT,
    updated_at    TEXT NOT NULL,
    UNIQUE (table_id, column_name)
);

CREATE TABLE IF NOT EXISTS health_rules (
    id           TEXT PRIMARY KEY,
    name         TEXT NOT NULL,
    table_name   TEXT NOT NULL,
    column_name  TEXT,
    rule_type    TEXT NOT NULL CHECK (rule_type IN (
                     'null_rate', 'uniqueness', 'enum_domain', 'value_range',
                     'freshness', 'row_volume', 'cross_table_consistency', 'diff_consistency')),
    threshold    REAL,
    params_json  TEXT NOT NULL DEFAULT '{}',
    severity     TEXT NOT NULL DEFAULT 'medium' CHECK (severity IN ('high', 'medium', 'low')),
    enabled      INTEGER NOT NULL DEFAULT 1,
    is_default   INTEGER NOT NULL DEFAULT 0,
    description  TEXT,
    created_at   TEXT NOT NULL,
    updated_at   TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS health_runs (
    id                      INTEGER PRIMARY KEY AUTOINCREMENT,
    status                  TEXT NOT NULL DEFAULT 'completed',
    rules_total             INTEGER NOT NULL DEFAULT 0,
    rules_passed            INTEGER NOT NULL DEFAULT 0,
    issues_total            INTEGER NOT NULL DEFAULT 0,
    issues_by_severity_json TEXT NOT NULL DEFAULT '{}',
    issues_by_rule_type_json TEXT NOT NULL DEFAULT '{}',
    duration_ms             INTEGER,
    error_message           TEXT,
    started_at              TEXT NOT NULL,
    finished_at             TEXT
);

CREATE TABLE IF NOT EXISTS health_issues (
    id             INTEGER PRIMARY KEY AUTOINCREMENT,
    run_id         INTEGER NOT NULL REFERENCES health_runs(id) ON DELETE CASCADE,
    rule_id        TEXT,
    rule_type      TEXT NOT NULL,
    table_name     TEXT NOT NULL,
    column_name    TEXT,
    severity       TEXT NOT NULL CHECK (severity IN ('high', 'medium', 'low')),
    title          TEXT NOT NULL,
    description    TEXT,
    evidence_json  TEXT NOT NULL DEFAULT '{}',
    suggestion     TEXT,
    status         TEXT NOT NULL DEFAULT 'open' CHECK (status IN ('open', 'ignored', 'resolved')),
    created_at     TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_health_issues_run ON health_issues(run_id);

CREATE TABLE IF NOT EXISTS metrics (
    id                  TEXT PRIMARY KEY,
    name                TEXT NOT NULL UNIQUE,
    aliases_json        TEXT NOT NULL DEFAULT '[]',
    definition          TEXT NOT NULL DEFAULT '',
    base_table          TEXT,
    base_joins_json     TEXT NOT NULL DEFAULT '[]',
    dimensions_json     TEXT NOT NULL DEFAULT '[]',
    filters_json        TEXT NOT NULL DEFAULT '[]',
    time_field          TEXT,
    formula             TEXT,
    source_sql          TEXT,
    source_tables_json  TEXT NOT NULL DEFAULT '[]',
    owner               TEXT NOT NULL DEFAULT 'owner',
    status              TEXT NOT NULL DEFAULT 'draft' CHECK (status IN ('draft', 'active', 'disabled')),
    unit                TEXT,
    is_additive         INTEGER,
    precision           INTEGER,
    current_version     INTEGER NOT NULL DEFAULT 1,
    change_note         TEXT,
    created_at          TEXT NOT NULL,
    updated_at          TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS metric_versions (
    id             INTEGER PRIMARY KEY AUTOINCREMENT,
    metric_id      TEXT NOT NULL REFERENCES metrics(id) ON DELETE CASCADE,
    version        INTEGER NOT NULL,
    snapshot_json  TEXT NOT NULL,
    change_note    TEXT,
    created_by     TEXT NOT NULL DEFAULT 'local_user',
    created_at     TEXT NOT NULL,
    UNIQUE (metric_id, version)
);
CREATE INDEX IF NOT EXISTS idx_metric_versions_metric ON metric_versions(metric_id);

CREATE TABLE IF NOT EXISTS sql_imports (
    id                        INTEGER PRIMARY KEY AUTOINCREMENT,
    filename                  TEXT,
    raw_sql                   TEXT NOT NULL,
    draft_json                TEXT NOT NULL DEFAULT '{}',
    parse_status              TEXT NOT NULL DEFAULT 'ok' CHECK (parse_status IN ('ok', 'partial', 'failed')),
    parser                    TEXT,
    warnings_json             TEXT NOT NULL DEFAULT '[]',
    confirmed_metric_ids_json TEXT NOT NULL DEFAULT '[]',
    created_at                TEXT NOT NULL,
    confirmed_at              TEXT
);

CREATE TABLE IF NOT EXISTS qa_history (
    id                   INTEGER PRIMARY KEY AUTOINCREMENT,
    question             TEXT NOT NULL,
    mode                 TEXT,
    answer_type          TEXT NOT NULL CHECK (answer_type IN ('answer', 'clarification')),
    intent               TEXT,
    plan_json            TEXT,
    sql                  TEXT,
    answer_json          TEXT NOT NULL,
    metric_ids_json      TEXT NOT NULL DEFAULT '[]',
    validation_json      TEXT,
    parser               TEXT,
    latency_ms           INTEGER,
    feedback_status      TEXT,
    created_at           TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_qa_history_created ON qa_history(created_at);

CREATE TABLE IF NOT EXISTS feedback (
    id                  INTEGER PRIMARY KEY AUTOINCREMENT,
    qa_id               INTEGER NOT NULL REFERENCES qa_history(id) ON DELETE CASCADE,
    rating              TEXT NOT NULL CHECK (rating IN ('up', 'down')),
    error_type          TEXT,
    note                TEXT,
    correct_value       TEXT,
    status              TEXT NOT NULL DEFAULT 'open' CHECK (status IN ('open', 'fixing', 'fixed', 'rejected')),
    resolution_note     TEXT,
    regression_case_id  TEXT,
    created_at          TEXT NOT NULL,
    updated_at          TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_feedback_qa ON feedback(qa_id);

CREATE TABLE IF NOT EXISTS eval_cases (
    id                        TEXT PRIMARY KEY,
    question                  TEXT NOT NULL,
    expected_behavior         TEXT,
    expected_intent           TEXT,
    expected_metric_id        TEXT,
    expected_candidates_json  TEXT NOT NULL DEFAULT '[]',
    expected_terms_json       TEXT NOT NULL DEFAULT '[]',
    expected_dimensions_json  TEXT NOT NULL DEFAULT '[]',
    expected_filters_json     TEXT NOT NULL DEFAULT '[]',
    expected_time_range_json  TEXT,
    expected_granularity      TEXT,
    expected_limit            INTEGER,
    expected_sort             TEXT,
    expected_note             TEXT,
    expected_answer_json      TEXT,
    expected_sql              TEXT,
    source                    TEXT NOT NULL DEFAULT 'seed' CHECK (source IN ('seed', 'feedback')),
    active                    INTEGER NOT NULL DEFAULT 1,
    feedback_id               INTEGER,
    created_at                TEXT NOT NULL,
    updated_at                TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS eval_runs (
    id                     INTEGER PRIMARY KEY AUTOINCREMENT,
    mode                   TEXT NOT NULL DEFAULT 'rule',
    model                  TEXT,
    total_cases            INTEGER NOT NULL DEFAULT 0,
    passed_cases           INTEGER NOT NULL DEFAULT 0,
    accuracy               REAL NOT NULL DEFAULT 0,
    baseline_status        TEXT NOT NULL DEFAULT 'skipped',
    baseline_total         INTEGER,
    baseline_passed        INTEGER,
    baseline_accuracy      REAL,
    baseline_note          TEXT,
    baseline_results_json  TEXT,
    case_results_json      TEXT NOT NULL DEFAULT '[]',
    created_at             TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS diff_datasets (
    id            TEXT PRIMARY KEY,
    filename      TEXT,
    name          TEXT,
    table_name    TEXT,
    columns_json  TEXT NOT NULL DEFAULT '[]',
    row_count     INTEGER NOT NULL DEFAULT 0,
    created_at    TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS diff_tasks (
    id                   INTEGER PRIMARY KEY AUTOINCREMENT,
    name                 TEXT,
    side_a_ref_json      TEXT NOT NULL,
    side_b_ref_json      TEXT NOT NULL,
    keys_json            TEXT NOT NULL DEFAULT '[]',
    compare_columns_json TEXT,
    tolerance_json       TEXT NOT NULL DEFAULT '{}',
    agg_json             TEXT NOT NULL DEFAULT '[]',
    status               TEXT NOT NULL,
    result_json          TEXT NOT NULL DEFAULT '{}',
    duration_ms          INTEGER,
    created_at           TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS app_settings (
    key         TEXT PRIMARY KEY,
    value_json  TEXT NOT NULL,
    updated_at  TEXT NOT NULL
);
"""


def now_iso() -> str:
    """本地时间 ISO 8601（秒级，无时区后缀，项目统一时间格式）。"""
    return datetime.now().replace(microsecond=0).isoformat(timespec="seconds")


def ensure_dirs() -> None:
    for d in (config.DATA_DIR, config.UPLOAD_DIR, config.REPORT_DIR):
        d.mkdir(parents=True, exist_ok=True)


def get_demo_conn(read_only: bool = True) -> duckdb.DuckDBPyConnection:
    """打开演示库 DuckDB 连接。文件不存在时抛出 FileNotFoundError。"""
    if not config.DEMO_DB_PATH.exists():
        raise FileNotFoundError(
            f"演示库不存在：{config.DEMO_DB_PATH}，请先运行 python scripts/gen_demo_data.py"
        )
    return duckdb.connect(str(config.DEMO_DB_PATH), read_only=read_only)


def get_meta_conn() -> sqlite3.Connection:
    """打开应用 SQLite 元数据库连接（Row 工厂，启用外键）。调用方负责 close。"""
    config.META_DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(str(config.META_DB_PATH), check_same_thread=False, timeout=15)
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA foreign_keys = ON")
    return con


@contextmanager
def meta_conn() -> Iterator[sqlite3.Connection]:
    con = get_meta_conn()
    try:
        yield con
        con.commit()
    except Exception:
        con.rollback()
        raise
    finally:
        con.close()


def init_meta_db() -> None:
    """建表并种子化默认数据（幂等）。应用启动与测试都会调用。"""
    ensure_dirs()
    with meta_conn() as con:
        con.executescript(META_SCHEMA_SQL)
        # 内置演示库数据源
        row = con.execute("SELECT id FROM datasources WHERE type = 'duckdb_demo'").fetchone()
        if row is None:
            con.execute(
                "INSERT INTO datasources (type, name, path, table_name, status, config_json, created_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?)",
                (
                    "duckdb_demo",
                    "内置演示库（政务合成数据）",
                    config.rel_path(config.DEMO_DB_PATH),
                    None,
                    "connected",
                    json.dumps({"disclaimer": "全部为合成数据"}, ensure_ascii=False),
                    now_iso(),
                ),
            )
        # 默认设置
        for key, value in (
            ("llm_config", config.DEFAULT_LLM_SETTINGS),
            ("guardrails", config.DEFAULT_GUARDRAIL_SETTINGS),
        ):
            exists = con.execute("SELECT 1 FROM app_settings WHERE key = ?", (key,)).fetchone()
            if exists is None:
                con.execute(
                    "INSERT INTO app_settings (key, value_json, updated_at) VALUES (?, ?, ?)",
                    (key, json.dumps(value, ensure_ascii=False), now_iso()),
                )


def read_setting(con: sqlite3.Connection, key: str) -> dict[str, Any]:
    row = con.execute("SELECT value_json FROM app_settings WHERE key = ?", (key,)).fetchone()
    if row is None:
        return {}
    try:
        data = json.loads(row["value_json"])
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def write_setting(con: sqlite3.Connection, key: str, value: dict[str, Any]) -> None:
    con.execute(
        "INSERT INTO app_settings (key, value_json, updated_at) VALUES (?, ?, ?) "
        "ON CONFLICT(key) DO UPDATE SET value_json = excluded.value_json, updated_at = excluded.updated_at",
        (key, json.dumps(value, ensure_ascii=False), now_iso()),
    )


def get_llm_settings(con: sqlite3.Connection) -> dict[str, Any]:
    merged = dict(config.DEFAULT_LLM_SETTINGS)
    merged.update(read_setting(con, "llm_config"))
    return merged


def get_guardrail_settings(con: sqlite3.Connection) -> dict[str, Any]:
    merged = dict(config.DEFAULT_GUARDRAIL_SETTINGS)
    merged.update(read_setting(con, "guardrails"))
    return merged
