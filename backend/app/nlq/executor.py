"""只读 SQL 护栏执行器（CONTRACT §7.3.2）。

- 仅允许单条 SELECT / WITH ... SELECT，禁止多语句、注释绕过、DDL/DML/管理语句；
- 使用 sqlglot（DuckDB 方言）做 AST 级校验，并在 read_only DuckDB 连接执行；
- 超时：DuckDB interrupt() 定时中止 → ApiError("SQL_TIMEOUT", 400)；
- 行数上限由调用方传入 max_fetch_rows 保护（超限 → SQL_NOT_ALLOWED）。
"""
from __future__ import annotations

import re
import threading
import time
from datetime import date, datetime, time as dt_time
from decimal import Decimal
from typing import Any
from uuid import UUID

import duckdb
import sqlglot
from sqlglot import exp

from .. import storage
from ..api.errors import ApiError

_FORBIDDEN_WORDS = (
    "INSERT",
    "UPDATE",
    "DELETE",
    "DROP",
    "ALTER",
    "CREATE",
    "TRUNCATE",
    "REPLACE",
    "MERGE",
    "ATTACH",
    "DETACH",
    "COPY",
    "PRAGMA",
    "CALL",
    "EXPORT",
    "IMPORT",
    "INSTALL",
    "LOAD",
    "GRANT",
    "REVOKE",
    "VACUUM",
)
_FORBIDDEN_WORD_RE = re.compile(r"\b(" + "|".join(_FORBIDDEN_WORDS) + r")\b", re.I)

_FORBIDDEN_NODE_NAMES = (
    "Insert",
    "Update",
    "Delete",
    "Drop",
    "Alter",
    "Create",
    "Command",
    "Merge",
    "Copy",
    "Attach",
    "Detach",
    "Pragma",
    "Set",
    "Use",
    "Commit",
    "Rollback",
    "Transaction",
    "TruncateTable",
    "LoadData",
    "Into",
)
_FORBIDDEN_NODES = tuple(
    t for t in (getattr(exp, name, None) for name in _FORBIDDEN_NODE_NAMES) if isinstance(t, type)
)


def _mask_literals_and_identifiers(sql: str) -> str:
    """把单引号字符串、双引号/反引号标识符替换为空白，保留注释标记用于检测。"""
    out: list[str] = []
    i = 0
    n = len(sql)
    state = "code"
    while i < n:
        ch = sql[i]
        if state == "code":
            if ch == "'":
                state = "single"
                out.append(" ")
                i += 1
                continue
            if ch == '"':
                state = "double"
                out.append(" ")
                i += 1
                continue
            if ch == "`":
                state = "backtick"
                out.append(" ")
                i += 1
                continue
            if ch == "-" and i + 1 < n and sql[i + 1] == "-":
                out.append("--")
                i += 2
                continue
            if ch == "/" and i + 1 < n and sql[i + 1] == "*":
                out.append("/*")
                i += 2
                continue
            if ch == "*" and i + 1 < n and sql[i + 1] == "/":
                out.append("*/")
                i += 2
                continue
            out.append(ch)
            i += 1
        elif state == "single":
            if ch == "'":
                if i + 1 < n and sql[i + 1] == "'":
                    i += 2
                    continue
                state = "code"
            i += 1
        elif state == "double":
            if ch == '"':
                if i + 1 < n and sql[i + 1] == '"':
                    i += 2
                    continue
                state = "code"
            i += 1
        else:  # backtick
            if ch == "`":
                state = "code"
            i += 1
    if state != "code":
        raise ApiError("SQL_NOT_ALLOWED", "只读 SQL 护栏：引号未闭合，无法解析 SQL", 400)
    return "".join(out)


def validate_read_only_sql(sql: Any) -> str:
    """只读 SQL 护栏；通过返回原 SQL 字符串，否则抛 ApiError(SQL_NOT_ALLOWED, 400)。"""
    if not isinstance(sql, str) or not sql.strip():
        raise ApiError("SQL_NOT_ALLOWED", "只读 SQL 护栏：SQL 不能为空", 400)

    code = _mask_literals_and_identifiers(sql)
    if "--" in code or "/*" in code or "*/" in code:
        raise ApiError("SQL_NOT_ALLOWED", "只读 SQL 护栏：禁止包含 SQL 注释（-- 或 /* */）", 400)

    stripped = code.strip()
    if not stripped:
        raise ApiError("SQL_NOT_ALLOWED", "只读 SQL 护栏：SQL 不能为空", 400)
    body = stripped[:-1].strip() if stripped.endswith(";") else stripped
    if not body:
        raise ApiError("SQL_NOT_ALLOWED", "只读 SQL 护栏：SQL 不能为空", 400)
    if ";" in body:
        raise ApiError("SQL_NOT_ALLOWED", "只读 SQL 护栏：仅允许单条语句（禁止多语句/分号）", 400)

    hit = _FORBIDDEN_WORD_RE.search(body)
    if hit:
        word = hit.group(1).upper()
        raise ApiError("SQL_NOT_ALLOWED", f"只读 SQL 护栏：禁止 {word} 等写操作/管理语句", 400)

    try:
        exprs = sqlglot.parse(sql, read="duckdb")
    except Exception as exc:  # noqa: BLE001
        raise ApiError("SQL_NOT_ALLOWED", f"只读 SQL 护栏：SQL 解析失败（{exc}）", 400) from exc
    exprs = [e for e in exprs if e is not None]
    if len(exprs) != 1:
        raise ApiError("SQL_NOT_ALLOWED", "只读 SQL 护栏：仅允许单条 SELECT / WITH ... SELECT 查询", 400)
    root = exprs[0]
    if not isinstance(root, (exp.Select, exp.Union)):
        raise ApiError(
            "SQL_NOT_ALLOWED",
            f"只读 SQL 护栏：仅允许 SELECT / WITH ... SELECT 只读查询（当前为 {type(root).__name__}）",
            400,
        )
    for node in root.walk():
        if _FORBIDDEN_NODES and isinstance(node, _FORBIDDEN_NODES):
            raise ApiError(
                "SQL_NOT_ALLOWED",
                f"只读 SQL 护栏：禁止 {type(node).__name__} 等写操作/管理语句",
                400,
            )
        if isinstance(node, exp.Select) and node.args.get("into"):
            raise ApiError("SQL_NOT_ALLOWED", "只读 SQL 护栏：禁止 SELECT ... INTO", 400)
    return sql


def _jsonable(value: Any) -> Any:
    if isinstance(value, Decimal):
        return float(value)
    if isinstance(value, (datetime, date, dt_time)):
        return value.isoformat()
    if isinstance(value, UUID):
        return str(value)
    if isinstance(value, (bytes, bytearray)):
        return bytes(value).decode("utf-8", errors="replace")
    return value


def execute_readonly_sql(
    sql: str,
    *,
    timeout_s: float | None = None,
    max_fetch_rows: int | None = None,
) -> dict[str, Any]:
    """校验并只读执行单条 SELECT SQL。超时抛 ApiError(SQL_TIMEOUT, 400)。"""
    validate_read_only_sql(sql)

    if timeout_s is None:
        timeout_s = 15.0
        try:
            con_meta = storage.get_meta_conn()
            try:
                guard = storage.get_guardrail_settings(con_meta)
                timeout_s = float(guard.get("query_timeout_s", 15))
            finally:
                con_meta.close()
        except Exception:
            timeout_s = 15.0
    try:
        timeout_val = float(timeout_s)
    except (TypeError, ValueError):
        timeout_val = 15.0
    if timeout_val <= 0:
        timeout_val = 15.0

    try:
        con = storage.get_demo_conn(read_only=True)
    except FileNotFoundError as exc:
        raise ApiError("DEMO_DB_NOT_FOUND", str(exc), 500) from exc

    timed_out = {"flag": False}

    def _interrupt() -> None:
        timed_out["flag"] = True
        try:
            con.interrupt()
        except Exception:
            pass

    timer = threading.Timer(timeout_val, _interrupt)
    timer.daemon = True
    start = time.perf_counter()
    try:
        timer.start()
        cur = con.execute(sql)
        columns = [d[0] for d in (cur.description or [])]
        rows = cur.fetchall()
    except Exception as exc:  # noqa: BLE001
        if timed_out["flag"] or "interrupt" in str(exc).lower():
            raise ApiError(
                "SQL_TIMEOUT", f"只读 SQL 执行超时（超过 {timeout_val:g} 秒，已中止）", 400
            ) from exc
        raise ApiError("SQL_EXECUTION_ERROR", f"SQL 执行失败：{exc}", 400) from exc
    finally:
        timer.cancel()
        try:
            con.close()
        except Exception:
            pass
    elapsed_ms = int((time.perf_counter() - start) * 1000)

    if max_fetch_rows is not None and len(rows) > int(max_fetch_rows):
        raise ApiError(
            "SQL_NOT_ALLOWED", f"只读 SQL 护栏：查询结果超过行数上限 {int(max_fetch_rows)} 行", 400
        )

    converted = [[_jsonable(v) for v in row] for row in rows]
    return {
        "columns": columns,
        "rows": converted,
        "row_count": len(converted),
        "elapsed_ms": elapsed_ms,
    }


# 便于其他模块以更短名字调用
execute_sql = execute_readonly_sql
