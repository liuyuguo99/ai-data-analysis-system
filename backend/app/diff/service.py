"""对拍服务层：数据集上传、对拍历史查询、HTML/JSON 导出（CONTRACT §4.5 / §9）。"""
from __future__ import annotations

import html
import io
import json
import re
import uuid
from typing import Any

from .. import config, storage
from ..api.errors import ApiError
from . import engine

MAX_DATASET_BYTES = 20 * 1024 * 1024
_DATASET_ID_RE = re.compile(r"^ds_[0-9a-f]{8}$")


def _err(code: str, message: str, status_code: int = 400) -> ApiError:
    return ApiError(code, message, status_code)


def _safe_filename(filename: str | None) -> str:
    raw = (filename or "").replace("\\", "/").split("/")[-1].strip()
    raw = raw.replace("\x00", "")
    if not raw or raw in (".", ".."):
        return "dataset.csv"
    return raw[:120]


def _ensure_meta_tables() -> None:
    try:
        con = storage.get_meta_conn()
        try:
            row = con.execute(
                "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'diff_datasets'"
            ).fetchone()
            if row is not None:
                cols = {r[1] for r in con.execute("PRAGMA table_info(diff_datasets)").fetchall()}
                if "name" not in cols:
                    con.execute("ALTER TABLE diff_datasets ADD COLUMN name TEXT")
                    con.commit()
        finally:
            con.close()
    except Exception:  # noqa: BLE001
        row = None
    if row is None:
        storage.init_meta_db()


# ---------------------------------------------------------------------------
# 数据集上传
# ---------------------------------------------------------------------------
def upload_dataset(filename: str | None, content: bytes, name: str | None = None) -> dict[str, Any]:
    """上传 CSV/XLSX 对拍数据集（≤20MB），落盘并记录 diff_datasets。"""
    if not content:
        raise _err("EMPTY_FILE", "上传文件为空", 400)
    if len(content) > MAX_DATASET_BYTES:
        raise _err("FILE_TOO_LARGE", "上传文件超过 20MB 上限，请拆分或压缩后再上传", 413)
    safe_name = _safe_filename(filename)
    try:
        columns, rows = engine.parse_dataset_content(safe_name, content)
    except ApiError:
        raise
    except Exception as exc:  # noqa: BLE001
        raise _err("INVALID_FILE", f"文件解析失败：{exc}", 400) from exc
    if not columns:
        raise _err("INVALID_FILE", "文件缺少表头列，无法解析", 400)
    col_meta = engine.infer_column_types(columns, rows)
    row_count = len(rows)
    created_at = storage.now_iso()
    display_name = name.strip() if isinstance(name, str) and name.strip() else None

    _ensure_meta_tables()
    con = storage.get_meta_conn()
    dataset_id = ""
    path = None
    try:
        for _ in range(20):
            candidate = f"ds_{uuid.uuid4().hex[:8]}"
            exists = con.execute(
                "SELECT 1 FROM diff_datasets WHERE id = ?", [candidate]
            ).fetchone()
            if exists is None:
                dataset_id = candidate
                break
        if not dataset_id:
            raise _err("INTERNAL_ERROR", "无法生成对拍数据集 ID", 500)
        config.UPLOAD_DIR.mkdir(parents=True, exist_ok=True)
        path = config.UPLOAD_DIR / f"diff_{dataset_id}_{safe_name}"
        path.write_bytes(content)
        try:
            con.execute(
                "INSERT INTO diff_datasets (id, filename, name, table_name, columns_json, row_count, created_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?)",
                (
                    dataset_id,
                    safe_name,
                    display_name,
                    f"diff_{dataset_id}",
                    json.dumps(col_meta, ensure_ascii=False),
                    row_count,
                    created_at,
                ),
            )
            con.commit()
        except Exception:
            con.rollback()
            if path is not None and path.exists():
                try:
                    path.unlink()
                except Exception:  # noqa: BLE001
                    pass
            raise
    finally:
        con.close()

    return {
        "dataset_id": dataset_id,
        "filename": safe_name,
        "name": display_name,
        "columns": col_meta,
        "row_count": row_count,
        "created_at": created_at,
    }


# ---------------------------------------------------------------------------
# 历史查询
# ---------------------------------------------------------------------------
def _load_task_result(row: Any) -> dict[str, Any]:
    try:
        data = json.loads(row["result_json"] or "{}")
        if not isinstance(data, dict):
            data = {}
    except Exception:  # noqa: BLE001
        data = {}
    return data


def list_diff_tasks(limit: int = 20, offset: int = 0) -> dict[str, Any]:
    limit_val = max(1, min(100, int(limit)))
    offset_val = max(0, int(offset))
    _ensure_meta_tables()
    con = storage.get_meta_conn()
    try:
        total = int(con.execute("SELECT COUNT(*) FROM diff_tasks").fetchone()[0])
        rows = con.execute(
            "SELECT * FROM diff_tasks ORDER BY id DESC LIMIT ? OFFSET ?",
            [limit_val, offset_val],
        ).fetchall()
    finally:
        con.close()
    items: list[dict[str, Any]] = []
    for row in rows:
        result = _load_task_result(row)
        key_diff = result.get("key_diff") or {}
        field_diff = result.get("field_diff") or {}
        row_count = result.get("row_count") or {}
        items.append(
            {
                "id": row["id"],
                "name": row["name"],
                "status": result.get("status") or row["status"],
                "row_count_a": row_count.get("a"),
                "row_count_b": row_count.get("b"),
                "only_in_a": key_diff.get("only_in_a_count", 0),
                "only_in_b": key_diff.get("only_in_b_count", 0),
                "field_diff_rows": field_diff.get("diff_rows", 0),
                "duration_ms": row["duration_ms"],
                "created_at": row["created_at"],
            }
        )
    return {"items": items, "total": total}


def get_diff_task(diff_id: int) -> dict[str, Any]:
    _ensure_meta_tables()
    con = storage.get_meta_conn()
    try:
        row = con.execute("SELECT * FROM diff_tasks WHERE id = ?", [int(diff_id)]).fetchone()
    finally:
        con.close()
    if row is None:
        raise _err("DIFF_NOT_FOUND", f"对拍任务不存在：{diff_id}", 404)
    result = _load_task_result(row)
    if not result:
        result = {
            "id": row["id"],
            "name": row["name"],
            "status": row["status"],
            "created_at": row["created_at"],
            "duration_ms": row["duration_ms"],
        }
    result.setdefault("id", row["id"])
    result.setdefault("name", row["name"])
    result.setdefault("status", row["status"])
    result.setdefault("created_at", row["created_at"])
    return result


# ---------------------------------------------------------------------------
# 导出
# ---------------------------------------------------------------------------
def _esc(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, (dict, list)):
        text = json.dumps(value, ensure_ascii=False)
    else:
        text = str(value)
    return html.escape(text, quote=True)


def _fmt_val(value: Any) -> str:
    if value is None:
        return "NULL"
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, float):
        return f"{value:.6g}" if abs(value) < 1e15 else str(value)
    return _esc(value)


_HTML_CSS = """
*{box-sizing:border-box}
body{margin:0;background:#f5f7fa;color:#1f2937;font-family:'Microsoft YaHei','PingFang SC',Arial,sans-serif;font-size:13px}
.wrap{max-width:1180px;margin:0 auto;padding:24px}
h1{margin:0 0 6px;font-size:22px}
h2{margin:24px 0 10px;font-size:16px;border-left:4px solid #2563eb;padding-left:8px}
.sub{color:#6b7280;font-size:12px;margin-bottom:16px}
.cards{display:flex;gap:12px;flex-wrap:wrap;margin:14px 0}
.card{background:#fff;border:1px solid #e5e7eb;border-radius:8px;padding:10px 16px;min-width:120px}
.card .k{color:#6b7280;font-size:12px}
.card .v{font-size:18px;font-weight:600;margin-top:4px}
.badge{display:inline-block;padding:2px 10px;border-radius:10px;font-weight:600;font-size:13px;color:#fff}
.badge.pass{background:#16a34a}
.badge.fail{background:#dc2626}
.meta{display:flex;flex-wrap:wrap;gap:8px 22px;color:#374151;background:#fff;border:1px solid #e5e7eb;border-radius:8px;padding:10px 14px;margin-bottom:8px}
.summary{background:#fff;border:1px solid #e5e7eb;border-left:4px solid #2563eb;border-radius:6px;padding:10px 14px;margin:10px 0}
table{border-collapse:collapse;width:100%;background:#fff;margin:8px 0 14px;font-size:12px}
th,td{border:1px solid #e5e7eb;padding:6px 8px;text-align:left;vertical-align:top}
th{background:#f1f5f9;font-weight:600}
pre{margin:0;white-space:pre-wrap;word-break:break-all;font-size:12px;font-family:Consolas,monospace}
.empty{background:#fff;border:1px dashed #cbd5e1;color:#6b7280;padding:14px;border-radius:6px;margin:8px 0}
.muted{color:#6b7280}
.ok{color:#16a34a;font-weight:600}
.bad{color:#dc2626;font-weight:600}
.footer{margin-top:28px;color:#6b7280;font-size:12px;border-top:1px solid #e5e7eb;padding-top:10px}
"""


def _ref_summary(ref: Any) -> str:
    if not isinstance(ref, dict):
        return _esc(ref)
    typ = ref.get("type")
    if typ == "sql":
        return f"<pre>{_esc(ref.get('sql'))}</pre>"
    if typ == "table":
        return f"表：{_esc(ref.get('table'))}"
    if typ == "qa":
        return f"问答历史 ID：{_esc(ref.get('qa_id'))}"
    if typ == "dataset":
        return f"数据集 ID：{_esc(ref.get('dataset_id'))}"
    if typ == "inline":
        return f"内联数据：列 {_esc(ref.get('columns'))}，行数 {_esc(len(ref.get('rows') or []))}"
    return _esc(ref)


def _render_key_table(rows: list[dict[str, Any]], keys: list[str]) -> str:
    if not rows:
        return '<div class="empty">无</div>'
    parts = ['<table><thead><tr>']
    for k in keys:
        parts.append(f"<th>{_esc(k)}</th>")
    parts.append("</tr></thead><tbody>")
    for obj in rows:
        parts.append("<tr>")
        for k in keys:
            parts.append(f"<td>{_fmt_val(obj.get(k) if isinstance(obj, dict) else None)}</td>")
        parts.append("</tr>")
    parts.append("</tbody></table>")
    return "".join(parts)


def build_html_report(result: dict[str, Any]) -> str:
    """生成自包含中文对拍报告（无外部资源/脚本）。"""
    status = str(result.get("status") or "")
    badge_cls = "pass" if status == "PASS" else "fail"
    keys = result.get("keys") or []
    side_a = result.get("side_a") or {}
    side_b = result.get("side_b") or {}
    key_check = result.get("key_check") or {}
    row_count = result.get("row_count") or {}
    key_diff = result.get("key_diff") or {}
    field_diff = result.get("field_diff") or {}
    agg_diff = result.get("aggregation_diff") or []

    parts: list[str] = []
    parts.append('<!DOCTYPE html><html lang="zh-CN"><head><meta charset="utf-8">')
    parts.append(f"<title>对拍报告 #{_esc(result.get('id'))}</title>")
    parts.append(f"<style>{_HTML_CSS}</style></head><body><div class=\"wrap\">")
    parts.append("<h1>数据对拍报告</h1>")
    parts.append(
        '<div class="sub">AI 数据分析系统 · 对拍引擎结果（演示数据为政务合成数据）</div>'
    )

    parts.append('<div class="cards">')
    parts.append(
        f'<div class="card"><div class="k">结论</div>'
        f'<div class="v"><span class="badge {badge_cls}">{_esc(status)}</span></div></div>'
    )
    parts.append(
        f'<div class="card"><div class="k">A 侧行数</div><div class="v">{_esc(side_a.get("row_count"))}</div></div>'
    )
    parts.append(
        f'<div class="card"><div class="k">B 侧行数</div><div class="v">{_esc(side_b.get("row_count"))}</div></div>'
    )
    parts.append(
        f'<div class="card"><div class="k">行数差</div><div class="v">{_esc(row_count.get("diff"))}</div></div>'
    )
    parts.append(
        f'<div class="card"><div class="k">字段差异行</div><div class="v">{_esc(field_diff.get("diff_rows"))}</div></div>'
    )
    parts.append(
        f'<div class="card"><div class="k">耗时(ms)</div><div class="v">{_esc(result.get("duration_ms"))}</div></div>'
    )
    parts.append("</div>")

    parts.append('<div class="meta">')
    parts.append(f'<span><b>任务编号：</b>#{_esc(result.get("id"))}</span>')
    parts.append(f'<span><b>任务名称：</b>{_esc(result.get("name"))}</span>')
    parts.append(f'<span><b>执行时间：</b>{_esc(result.get("created_at"))}</span>')
    parts.append(f'<span><b>对齐键：</b>{_esc("、".join(str(k) for k in keys))}</span>')
    parts.append(
        f'<span><b>对比列：</b>{_esc("、".join(str(c) for c in (result.get("compare_columns") or [])) or "（无）")}</span>'
    )
    tol = result.get("tolerance") or {}
    parts.append(
        f'<span><b>容差：</b>abs={_esc(tol.get("abs", 0))}，rel={_esc(tol.get("rel", 0))}</span>'
    )
    parts.append("</div>")

    parts.append(f'<div class="summary"><b>摘要：</b>{_esc(result.get("summary"))}</div>')
    if result.get("samples_truncated"):
        parts.append(
            '<div class="empty">样本列表已按 sample_limit 截断，计数为全量精确值。</div>'
        )

    # 两侧来源与行数
    parts.append("<h2>两侧来源与行数</h2>")
    parts.append(
        "<table><thead><tr><th>侧</th><th>类型</th><th>标签</th><th>行数</th>"
        "<th>列（column_names）</th><th>来源引用</th></tr></thead><tbody>"
    )
    for label, side in (("A 侧", side_a), ("B 侧", side_b)):
        ref = side.get("ref") or {}
        parts.append("<tr>")
        parts.append(f"<td>{_esc(label)}</td>")
        parts.append(f"<td>{_esc(ref.get('type') if isinstance(ref, dict) else '')}</td>")
        parts.append(f"<td>{_esc(side.get('label'))}</td>")
        parts.append(f"<td>{_esc(side.get('row_count'))}</td>")
        parts.append(f"<td>{_esc('、'.join(str(c) for c in (side.get('column_names') or [])))}</td>")
        parts.append(f"<td>{_ref_summary(ref)}</td>")
        parts.append("</tr>")
    parts.append("</tbody></table>")

    # 键唯一性检查
    parts.append("<h2>键唯一性检查</h2>")
    parts.append(
        "<table><thead><tr><th>检查项</th><th>结果</th></tr></thead><tbody>"
    )
    parts.append(
        f'<tr><td>是否通过</td><td class="{"ok" if key_check.get("ok") else "bad"}">'
        f'{"通过" if key_check.get("ok") else "存在重复键（未进行字段/聚合对拍）"}</td></tr>'
    )
    parts.append(
        f'<tr><td>A 侧重复键多出行数（duplicate_keys_a）</td><td>{_esc(key_check.get("duplicate_keys_a"))}</td></tr>'
    )
    parts.append(
        f'<tr><td>B 侧重复键多出行数（duplicate_keys_b）</td><td>{_esc(key_check.get("duplicate_keys_b"))}</td></tr>'
    )
    parts.append("</tbody></table>")
    if key_check.get("samples_a"):
        parts.append("<h3>A 侧重复键样本</h3>")
        parts.append(_render_key_table(key_check["samples_a"], list(keys)))
    if key_check.get("samples_b"):
        parts.append("<h3>B 侧重复键样本</h3>")
        parts.append(_render_key_table(key_check["samples_b"], list(keys)))

    # 键差集
    parts.append("<h2>键差集（全外连接）</h2>")
    parts.append(
        "<table><thead><tr><th>指标</th><th>数值</th></tr></thead><tbody>"
    )
    parts.append(f'<tr><td>仅在 A 侧（only_in_a_count）</td><td>{_esc(key_diff.get("only_in_a_count"))}</td></tr>')
    parts.append(f'<tr><td>仅在 B 侧（only_in_b_count）</td><td>{_esc(key_diff.get("only_in_b_count"))}</td></tr>')
    parts.append(f'<tr><td>共有键（common_count）</td><td>{_esc(key_diff.get("common_count"))}</td></tr>')
    parts.append("</tbody></table>")
    parts.append("<h3>仅在 A 侧样本</h3>")
    parts.append(_render_key_table(key_diff.get("only_in_a") or [], list(keys)))
    parts.append("<h3>仅在 B 侧样本</h3>")
    parts.append(_render_key_table(key_diff.get("only_in_b") or [], list(keys)))

    # 字段差异
    parts.append("<h2>字段差异</h2>")
    parts.append(
        "<table><thead><tr><th>共有行</th><th>差异行</th><th>差异率</th></tr></thead><tbody>"
        f'<tr><td>{_esc(field_diff.get("common_rows"))}</td>'
        f'<td>{_esc(field_diff.get("diff_rows"))}</td>'
        f'<td>{_esc(field_diff.get("diff_rate"))}</td></tr>'
        "</tbody></table>"
    )
    parts.append("<h3>按列汇总</h3>")
    by_column = field_diff.get("by_column") or []
    if not by_column:
        parts.append('<div class="empty">无字段差异列</div>')
    else:
        parts.append(
            "<table><thead><tr><th>列</th><th>差异行数（diff_count）</th></tr></thead><tbody>"
        )
        for item in by_column:
            parts.append(
                f'<tr><td>{_esc(item.get("column"))}</td><td>{_esc(item.get("diff_count"))}</td></tr>'
            )
        parts.append("</tbody></table>")
    parts.append("<h3>差异样本（跨列汇总）</h3>")
    samples = field_diff.get("samples") or []
    if not samples:
        parts.append('<div class="empty">无字段差异样本</div>')
    else:
        parts.append(
            "<table><thead><tr><th>键（key）</th><th>列</th><th>A 值</th><th>B 值</th><th>差值（a-b）</th></tr></thead><tbody>"
        )
        for s in samples:
            parts.append(
                f"<tr><td>{_esc(s.get('key'))}</td><td>{_esc(s.get('column'))}</td>"
                f"<td>{_fmt_val(s.get('a'))}</td><td>{_fmt_val(s.get('b'))}</td>"
                f"<td>{_fmt_val(s.get('diff'))}</td></tr>"
            )
        parts.append("</tbody></table>")

    # 聚合对拍
    parts.append("<h2>聚合对拍</h2>")
    if not agg_diff:
        parts.append('<div class="empty">未配置聚合对拍项</div>')
    else:
        for item in agg_diff:
            parts.append(
                f'<h3>{_esc(item.get("name"))}'
                f'<span class="muted">（dimensions={_esc(item.get("dimensions"))}，'
                f'measure={_esc(item.get("measure"))}，agg={_esc(item.get("agg"))}）</span></h3>'
            )
            parts.append(
                f'<div class="meta"><span><b>分组数：</b>{len(item.get("rows") or [])}</span>'
                f'<span><b>不一致行数（diff_count）：</b>{_esc(item.get("diff_count"))}</span>'
                f'<span><b>全部一致（all_equal）：</b>'
                f'<span class="{"ok" if item.get("all_equal") else "bad"}">'
                f'{"是" if item.get("all_equal") else "否"}</span></span></div>'
            )
            dims = item.get("dimensions") or []
            parts.append(
                "<table><thead><tr><th>分组键</th><th>A 侧值</th><th>B 侧值</th>"
                "<th>差值（a-b）</th><th>是否一致</th></tr></thead><tbody>"
            )
            for r in item.get("rows") or []:
                key_obj = r.get("key") or {}
                key_text = "、".join(f"{d}={key_obj.get(d)}" for d in dims) if dims else "（全局）"
                parts.append(
                    f"<tr><td>{_esc(key_text)}</td><td>{_fmt_val(r.get('a'))}</td>"
                    f"<td>{_fmt_val(r.get('b'))}</td><td>{_fmt_val(r.get('diff'))}</td>"
                    f'<td class="{"ok" if r.get("equal") else "bad"}">'
                    f'{"一致" if r.get("equal") else "不一致"}</td></tr>'
                )
            parts.append("</tbody></table>")

    parts.append(
        '<div class="footer">本报告由 AI 数据分析系统对拍引擎自动生成；'
        "演示库数据全部为程序合成的虚构政务数据。</div>"
    )
    parts.append("</div></body></html>")
    return "".join(parts)


def export_diff(diff_id: int, fmt: str) -> tuple[str, str, str]:
    """返回 (content, media_type, filename)；非法 format 抛 400 INVALID_FORMAT。"""
    fmt_norm = (fmt or "html").strip().lower()
    if fmt_norm not in ("html", "json"):
        raise _err("INVALID_FORMAT", f"导出格式非法：{fmt}（仅支持 html 或 json）", 400)
    result = get_diff_task(diff_id)
    if fmt_norm == "json":
        content = json.dumps(result, ensure_ascii=False, indent=2)
        return content, "application/json; charset=utf-8", f"diff_report_{diff_id}.json"
    content = build_html_report(result)
    return content, "text/html; charset=utf-8", f"diff_report_{diff_id}.html"
