"""反馈闭环与评测用例服务（CONTRACT §4.6 / §5.7 / §10.1）：

- 反馈 CRUD：错误类型校验、状态流转（open/fixing/fixed/rejected）、resolution_note 必填规则、
  create_eval_case 沉淀回归用例（fb_{id}）、qa_history.feedback_status 同步；
- 评测用例 CRUD + data/eval_set.json 幂等同步（source="seed"，保留 id 与回填字段）；
- 运行时 schema 兼容补齐：eval_cases 增加 expected_candidates/terms/limit/sort 列，
  eval_runs 增加 baseline_note / baseline_results_json 列（不改 storage.py，幂等 ALTER TABLE）。
"""
from __future__ import annotations

import json
import re
import uuid
from typing import Any

from .. import config, storage
from ..api.errors import ApiError

ERROR_TYPES = ("number_wrong", "metric_wrong", "misunderstood", "irrelevant", "other")
ERROR_TYPE_LABELS = {
    "number_wrong": "数字不对",
    "metric_wrong": "口径不对",
    "misunderstood": "理解错问题",
    "irrelevant": "答非所问",
    "other": "其他",
}
FEEDBACK_STATUSES = ("open", "fixing", "fixed", "rejected")
BEHAVIORS = ("ask", "explain", "clarify")
SOURCES = ("seed", "feedback")
GRANULARITIES = ("day", "month", "quarter", "year")
SORTS = ("value_desc", "value_asc")

_EVAL_CASE_EXTRA_COLUMNS = (
    ("expected_candidates_json", "TEXT NOT NULL DEFAULT '[]'"),
    ("expected_terms_json", "TEXT NOT NULL DEFAULT '[]'"),
    ("expected_limit", "INTEGER"),
    ("expected_sort", "TEXT"),
)
_EVAL_RUN_EXTRA_COLUMNS = (
    ("baseline_note", "TEXT"),
    ("baseline_results_json", "TEXT"),
)
_CASE_ID_RE = re.compile(r"^[A-Za-z0-9_][A-Za-z0-9_\-]{0,63}$")


def _err(code: str, message: str, status_code: int = 400) -> ApiError:
    return ApiError(code, message, status_code)


def _validation_error(message: str) -> ApiError:
    return ApiError("VALIDATION_ERROR", message, 422)


def _loads(raw: Any, default: Any) -> Any:
    if raw is None:
        return default
    if isinstance(raw, (list, dict)):
        return raw
    try:
        val = json.loads(raw)
        return val if val is not None else default
    except Exception:  # noqa: BLE001
        return default


def _dumps(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False)


# ---------------------------------------------------------------------------
# schema 兼容 / 元数据准备
# ---------------------------------------------------------------------------
def ensure_schema(con) -> None:
    """幂等补齐 eval_cases / eval_runs 的契约字段列（DDL 未含，见 B4 报告）。"""
    case_cols = {r["name"] for r in con.execute("PRAGMA table_info(eval_cases)").fetchall()}
    for col, ddl in _EVAL_CASE_EXTRA_COLUMNS:
        if col not in case_cols:
            con.execute(f"ALTER TABLE eval_cases ADD COLUMN {col} {ddl}")
    run_cols = {r["name"] for r in con.execute("PRAGMA table_info(eval_runs)").fetchall()}
    for col, ddl in _EVAL_RUN_EXTRA_COLUMNS:
        if col not in run_cols:
            con.execute(f"ALTER TABLE eval_runs ADD COLUMN {col} {ddl}")
    con.commit()


def ensure_ready() -> None:
    """确保 SQLite 元数据表已初始化（幂等）。"""
    try:
        con = storage.get_meta_conn()
        try:
            row = con.execute(
                "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'eval_cases'"
            ).fetchone()
        finally:
            con.close()
    except Exception:  # noqa: BLE001
        row = None
    if row is None:
        storage.init_meta_db()


# ---------------------------------------------------------------------------
# 反馈
# ---------------------------------------------------------------------------
def _feedback_from_row(row: Any, question: str | None) -> dict[str, Any]:
    return {
        "id": row["id"],
        "qa_id": row["qa_id"],
        "question": question if question is not None else "",
        "rating": row["rating"],
        "error_type": row["error_type"],
        "note": row["note"],
        "correct_value": row["correct_value"],
        "status": row["status"],
        "resolution_note": row["resolution_note"],
        "regression_case_id": row["regression_case_id"],
        "created_at": row["created_at"],
        "updated_at": row["updated_at"],
    }


def _validate_error_type(error_type: Any, *, required: bool) -> str | None:
    if error_type is None or (isinstance(error_type, str) and not error_type.strip()):
        if required:
            raise _err("ERROR_TYPE_REQUIRED", "点踩反馈必须填写错误类型 error_type", 400)
        return None
    if not isinstance(error_type, str) or error_type not in ERROR_TYPES:
        raise _validation_error(
            f"error_type 非法：{error_type!r}（仅支持 {'/'.join(ERROR_TYPES)}）"
        )
    return error_type


def create_feedback(payload: dict[str, Any]) -> dict[str, Any]:
    if not isinstance(payload, dict):
        raise _validation_error("反馈请求体必须是 JSON 对象")
    qa_id = payload.get("qa_id")
    if isinstance(qa_id, bool) or not isinstance(qa_id, int) or qa_id <= 0:
        raise _validation_error("qa_id 必须是正整数")
    rating = payload.get("rating")
    if rating not in ("up", "down"):
        raise _validation_error("rating 只能是 up 或 down")
    error_type = _validate_error_type(payload.get("error_type"), required=(rating == "down"))
    note = payload.get("note")
    if note is not None and not isinstance(note, str):
        raise _validation_error("note 必须是字符串")
    correct_value = payload.get("correct_value")
    if correct_value is not None and not isinstance(correct_value, str):
        raise _validation_error("correct_value 必须是字符串")

    ensure_ready()
    now = storage.now_iso()
    status = "open" if rating == "down" else "fixed"
    con = storage.get_meta_conn()
    try:
        qa_row = con.execute(
            "SELECT id, question FROM qa_history WHERE id = ?", [qa_id]
        ).fetchone()
        if qa_row is None:
            raise _err("QA_NOT_FOUND", f"问答历史不存在：{qa_id}", 404)
        cur = con.execute(
            "INSERT INTO feedback (qa_id, rating, error_type, note, correct_value, status, "
            "resolution_note, regression_case_id, created_at, updated_at) "
            "VALUES (?,?,?,?,?,?,?,?,?,?)",
            (qa_id, rating, error_type, note, correct_value, status, None, None, now, now),
        )
        feedback_id = int(cur.lastrowid)
        con.execute(
            "UPDATE qa_history SET feedback_status = ? WHERE id = ?", [rating, qa_id]
        )
        con.commit()
        row = con.execute("SELECT * FROM feedback WHERE id = ?", [feedback_id]).fetchone()
    except Exception:
        con.rollback()
        raise
    finally:
        con.close()
    return _feedback_from_row(row, qa_row["question"])


def list_feedback(
    rating: str | None = None,
    status: str | None = None,
    qa_id: int | None = None,
    limit: int = 20,
    offset: int = 0,
) -> dict[str, Any]:
    if rating is not None and rating not in ("up", "down"):
        raise _validation_error("rating 只能是 up 或 down")
    if status is not None and status not in FEEDBACK_STATUSES:
        raise _validation_error(f"status 非法：{status!r}")
    if qa_id is not None and (isinstance(qa_id, bool) or not isinstance(qa_id, int)):
        raise _validation_error("qa_id 必须是整数")
    limit_val = max(1, min(100, int(limit)))
    offset_val = max(0, int(offset))
    ensure_ready()

    where: list[str] = []
    args: list[Any] = []
    if rating is not None:
        where.append("f.rating = ?")
        args.append(rating)
    if status is not None:
        where.append("f.status = ?")
        args.append(status)
    if qa_id is not None:
        where.append("f.qa_id = ?")
        args.append(qa_id)
    where_sql = (" WHERE " + " AND ".join(where)) if where else ""
    con = storage.get_meta_conn()
    try:
        total = int(
            con.execute(f"SELECT COUNT(*) FROM feedback f{where_sql}", args).fetchone()[0]
        )
        rows = con.execute(
            f"SELECT f.*, q.question AS question FROM feedback f "
            f"LEFT JOIN qa_history q ON q.id = f.qa_id{where_sql} "
            f"ORDER BY f.id DESC LIMIT ? OFFSET ?",
            [*args, limit_val, offset_val],
        ).fetchall()
    finally:
        con.close()
    items = [_feedback_from_row(r, r["question"]) for r in rows]
    return {"items": items, "total": total}


def _normalize_case_field(field: str, value: Any) -> Any:
    """校验并规范化 EvalCase 可写字段。"""
    if field == "question":
        if not isinstance(value, str) or not value.strip():
            raise _validation_error("question 必须是非空字符串")
        return value.strip()
    if field == "expected_behavior":
        if value not in BEHAVIORS:
            raise _validation_error(
                f"expected_behavior 非法：{value!r}（仅支持 {'/'.join(BEHAVIORS)}）"
            )
        return value
    if field in ("expected_intent", "expected_metric_id", "expected_note", "expected_sql"):
        if value is not None and not isinstance(value, str):
            raise _validation_error(f"{field} 必须是字符串或 null")
        return value
    if field in ("expected_candidates", "expected_terms", "expected_dimensions", "expected_filters"):
        if value is None:
            return []
        if not isinstance(value, list):
            raise _validation_error(f"{field} 必须是数组")
        return value
    if field == "expected_time_range":
        if value is not None and not isinstance(value, dict):
            raise _validation_error("expected_time_range 必须是对象或 null")
        return value
    if field == "expected_granularity":
        if value is not None and value not in GRANULARITIES:
            raise _validation_error(
                f"expected_granularity 非法：{value!r}（仅支持 {'/'.join(GRANULARITIES)} 或 null）"
            )
        return value
    if field == "expected_limit":
        if value is None:
            return None
        if isinstance(value, bool) or not isinstance(value, int) or value < 1:
            raise _validation_error("expected_limit 必须是正整数或 null")
        return value
    if field == "expected_sort":
        if value is not None and value not in SORTS:
            raise _validation_error(
                f"expected_sort 非法：{value!r}（仅支持 {'/'.join(SORTS)} 或 null）"
            )
        return value
    if field == "expected_answer":
        if value is not None and not isinstance(value, (dict, list)):
            raise _validation_error("expected_answer 必须是对象/数组或 null")
        return value
    if field == "active":
        if not isinstance(value, bool):
            raise _validation_error("active 必须是布尔值")
        return value
    raise _validation_error(f"不支持的字段：{field}")


_CASE_FIELDS = (
    "question",
    "expected_behavior",
    "expected_intent",
    "expected_metric_id",
    "expected_candidates",
    "expected_terms",
    "expected_dimensions",
    "expected_filters",
    "expected_time_range",
    "expected_granularity",
    "expected_limit",
    "expected_sort",
    "expected_note",
    "expected_answer",
    "expected_sql",
    "active",
)


def _case_field_to_db(field: str, value: Any) -> tuple[str, Any]:
    """EvalCase API 字段 → (DB 列名, DB 值)。"""
    if field in ("question", "expected_behavior", "expected_intent", "expected_metric_id"):
        return field, value
    if field == "expected_candidates":
        return "expected_candidates_json", _dumps(value or [])
    if field == "expected_terms":
        return "expected_terms_json", _dumps(value or [])
    if field == "expected_dimensions":
        return "expected_dimensions_json", _dumps(value or [])
    if field == "expected_filters":
        return "expected_filters_json", _dumps(value or [])
    if field == "expected_time_range":
        return (
            "expected_time_range_json",
            _dumps(value) if value is not None else None,
        )
    if field == "expected_granularity":
        return "expected_granularity", value
    if field == "expected_limit":
        return "expected_limit", value
    if field == "expected_sort":
        return "expected_sort", value
    if field == "expected_note":
        return "expected_note", value
    if field == "expected_answer":
        return "expected_answer_json", _dumps(value) if value is not None else None
    if field == "expected_sql":
        return "expected_sql", value
    if field == "active":
        return "active", 1 if value else 0
    raise _validation_error(f"不支持的字段：{field}")


def _eval_case_from_row(row: Any) -> dict[str, Any]:
    return {
        "id": row["id"],
        "question": row["question"],
        "expected_behavior": row["expected_behavior"],
        "expected_intent": row["expected_intent"],
        "expected_metric_id": row["expected_metric_id"],
        "expected_candidates": _loads(row["expected_candidates_json"], []) or [],
        "expected_terms": _loads(row["expected_terms_json"], []) or [],
        "expected_dimensions": _loads(row["expected_dimensions_json"], []) or [],
        "expected_filters": _loads(row["expected_filters_json"], []) or [],
        "expected_time_range": _loads(row["expected_time_range_json"], None),
        "expected_granularity": row["expected_granularity"],
        "expected_limit": row["expected_limit"],
        "expected_sort": row["expected_sort"],
        "expected_note": row["expected_note"],
        "expected_answer": _loads(row["expected_answer_json"], None),
        "expected_sql": row["expected_sql"],
        "source": row["source"],
        "active": bool(row["active"]),
        "feedback_id": row["feedback_id"],
        "created_at": row["created_at"],
        "updated_at": row["updated_at"],
    }


def _insert_eval_case(con, *, case_id: str, data: dict[str, Any], source: str, feedback_id: int | None, now: str) -> None:
    defaults: dict[str, Any] = {
        "question": "",
        "expected_behavior": None,
        "expected_intent": None,
        "expected_metric_id": None,
        "expected_candidates": [],
        "expected_terms": [],
        "expected_dimensions": [],
        "expected_filters": [],
        "expected_time_range": None,
        "expected_granularity": None,
        "expected_limit": None,
        "expected_sort": None,
        "expected_note": None,
        "expected_answer": None,
        "expected_sql": None,
        "active": True,
    }
    merged = {**defaults, **data}
    db_cols = ["id"]
    db_vals: list[Any] = [case_id]
    for field in _CASE_FIELDS:
        col, val = _case_field_to_db(field, merged.get(field))
        db_cols.append(col)
        db_vals.append(val)
    db_cols.extend(["source", "feedback_id", "created_at", "updated_at"])
    db_vals.extend([source, feedback_id, now, now])
    placeholders = ", ".join("?" for _ in db_cols)
    con.execute(
        f"INSERT INTO eval_cases ({', '.join(db_cols)}) VALUES ({placeholders})", db_vals
    )


# ---------------------------------------------------------------------------
# 评测用例：seed 同步 + CRUD
# ---------------------------------------------------------------------------
def sync_seed_cases(con, *, only_if_empty: bool = False) -> int:
    """把 data/eval_set.json 的 cases 幂等同步入 eval_cases（source="seed"，保留 id）。

    - 不存在的用例插入，带上回填的 expected_answer/expected_sql；
    - 已存在的 seed 用例不重复插入：仅当库内 expected_answer/expected_sql 为空且 seed 文件有回填值时补齐，
      其余字段（如用户通过 PUT 修改的 active 等）保持不变；
    - 返回本次新插入的条数。
    """
    if only_if_empty:
        count = int(con.execute("SELECT COUNT(*) FROM eval_cases").fetchone()[0])
        if count > 0:
            return 0
    try:
        raw = config.EVAL_SET_PATH.read_text(encoding="utf-8")
        doc = json.loads(raw)
    except Exception:  # noqa: BLE001
        return 0
    cases = doc.get("cases") if isinstance(doc, dict) else None
    if not isinstance(cases, list):
        return 0
    now = storage.now_iso()
    inserted = 0
    for case in cases:
        if not isinstance(case, dict):
            continue
        case_id = case.get("id")
        question = case.get("question")
        if not isinstance(case_id, str) or not case_id.strip():
            continue
        if not isinstance(question, str) or not question.strip():
            continue
        existing = con.execute(
            "SELECT * FROM eval_cases WHERE id = ?", [case_id]
        ).fetchone()
        if existing is None:
            data = {
                "question": question.strip(),
                "expected_behavior": case.get("expected_behavior"),
                "expected_intent": case.get("expected_intent"),
                "expected_metric_id": case.get("expected_metric_id"),
                "expected_candidates": case.get("expected_candidates") or [],
                "expected_terms": case.get("expected_terms") or [],
                "expected_dimensions": case.get("expected_dimensions") or [],
                "expected_filters": case.get("expected_filters") or [],
                "expected_time_range": case.get("expected_time_range"),
                "expected_granularity": case.get("expected_granularity"),
                "expected_limit": case.get("expected_limit"),
                "expected_sort": case.get("expected_sort"),
                "expected_note": case.get("expected_note"),
                "expected_answer": case.get("expected_answer"),
                "expected_sql": case.get("expected_sql"),
                "active": bool(case.get("active", True)),
            }
            _insert_eval_case(
                con, case_id=case_id, data=data, source="seed", feedback_id=None, now=now
            )
            inserted += 1
            continue
        # 已存在：不重复插入；仅补齐回填字段（保留用户在库内的其他修改）
        if existing["source"] != "seed":
            continue
        updates: dict[str, Any] = {}
        seed_answer = case.get("expected_answer")
        if existing["expected_answer_json"] is None and seed_answer is not None:
            updates["expected_answer_json"] = _dumps(seed_answer)
        seed_sql = case.get("expected_sql")
        if (existing["expected_sql"] is None or existing["expected_sql"] == "") and seed_sql:
            updates["expected_sql"] = seed_sql
        if updates:
            sets = ", ".join(f"{col} = ?" for col in updates)
            con.execute(
                f"UPDATE eval_cases SET {sets}, updated_at = ? WHERE id = ?",
                [*updates.values(), now, case_id],
            )
    return inserted


def list_eval_cases(
    active: bool | None = None,
    source: str | None = None,
    limit: int = 100,
    offset: int = 0,
) -> dict[str, Any]:
    if source is not None and source not in SOURCES:
        raise _validation_error(f"source 非法：{source!r}（仅支持 {'/'.join(SOURCES)}）")
    limit_val = max(1, min(100, int(limit)))
    offset_val = max(0, int(offset))
    ensure_ready()
    con = storage.get_meta_conn()
    try:
        ensure_schema(con)
        sync_seed_cases(con)
        con.commit()
        where: list[str] = []
        args: list[Any] = []
        if active is not None:
            where.append("active = ?")
            args.append(1 if active else 0)
        if source is not None:
            where.append("source = ?")
            args.append(source)
        where_sql = (" WHERE " + " AND ".join(where)) if where else ""
        total = int(
            con.execute(f"SELECT COUNT(*) FROM eval_cases{where_sql}", args).fetchone()[0]
        )
        rows = con.execute(
            f"SELECT * FROM eval_cases{where_sql} ORDER BY id ASC LIMIT ? OFFSET ?",
            [*args, limit_val, offset_val],
        ).fetchall()
    finally:
        con.close()
    return {"items": [_eval_case_from_row(r) for r in rows], "total": total}


def get_eval_case(case_id: str) -> dict[str, Any] | None:
    ensure_ready()
    con = storage.get_meta_conn()
    try:
        ensure_schema(con)
        row = con.execute("SELECT * FROM eval_cases WHERE id = ?", [case_id]).fetchone()
    finally:
        con.close()
    return _eval_case_from_row(row) if row is not None else None


def create_eval_case(payload: dict[str, Any]) -> dict[str, Any]:
    if not isinstance(payload, dict):
        raise _validation_error("评测用例请求体必须是 JSON 对象")
    question = payload.get("question")
    if not isinstance(question, str) or not question.strip():
        raise _validation_error("question 必填且不能为空")
    if "expected_behavior" not in payload or payload.get("expected_behavior") is None:
        raise _validation_error("expected_behavior 必填（ask|explain|clarify）")
    data: dict[str, Any] = {}
    for field in _CASE_FIELDS:
        if field == "question":
            data["question"] = _normalize_case_field("question", question)
        elif field in payload:
            data[field] = _normalize_case_field(field, payload[field])
    data["expected_behavior"] = _normalize_case_field(
        "expected_behavior", payload.get("expected_behavior")
    )
    data.setdefault("active", True)

    ensure_ready()
    now = storage.now_iso()
    con = storage.get_meta_conn()
    try:
        ensure_schema(con)
        sync_seed_cases(con)
        raw_id = payload.get("id")
        if raw_id is not None and str(raw_id).strip() != "":
            case_id = str(raw_id).strip()
            if not _CASE_ID_RE.match(case_id):
                raise _validation_error(
                    f"评测用例 ID 非法：{case_id!r}（字母数字下划线/短横线，1~64 字符）"
                )
        else:
            case_id = ""
            for _ in range(20):
                candidate = f"custom_{uuid.uuid4().hex[:8]}"
                exists = con.execute(
                    "SELECT 1 FROM eval_cases WHERE id = ?", [candidate]
                ).fetchone()
                if exists is None:
                    case_id = candidate
                    break
            if not case_id:
                raise _err("INTERNAL_ERROR", "无法生成评测用例 ID", 500)
        exists = con.execute("SELECT 1 FROM eval_cases WHERE id = ?", [case_id]).fetchone()
        if exists is not None:
            raise _err("EVAL_CASE_EXISTS", f"评测用例 ID 已存在：{case_id}", 409)
        _insert_eval_case(
            con, case_id=case_id, data=data, source="seed", feedback_id=None, now=now
        )
        con.commit()
        row = con.execute("SELECT * FROM eval_cases WHERE id = ?", [case_id]).fetchone()
    except Exception:
        con.rollback()
        raise
    finally:
        con.close()
    return _eval_case_from_row(row)


def update_eval_case(case_id: str, payload: dict[str, Any]) -> dict[str, Any]:
    if not isinstance(payload, dict):
        raise _validation_error("评测用例请求体必须是 JSON 对象")
    ensure_ready()
    now = storage.now_iso()
    con = storage.get_meta_conn()
    try:
        ensure_schema(con)
        sync_seed_cases(con)
        row = con.execute("SELECT * FROM eval_cases WHERE id = ?", [case_id]).fetchone()
        if row is None:
            raise _err("EVAL_CASE_NOT_FOUND", f"评测用例不存在：{case_id}", 404)
        updates: dict[str, Any] = {}
        for field in _CASE_FIELDS:
            if field not in payload:
                continue
            value = _normalize_case_field(field, payload[field])
            col, db_val = _case_field_to_db(field, value)
            updates[col] = db_val
        if updates:
            sets = ", ".join(f"{col} = ?" for col in updates)
            con.execute(
                f"UPDATE eval_cases SET {sets}, updated_at = ? WHERE id = ?",
                [*updates.values(), now, case_id],
            )
        con.commit()
        row = con.execute("SELECT * FROM eval_cases WHERE id = ?", [case_id]).fetchone()
    except Exception:
        con.rollback()
        raise
    finally:
        con.close()
    return _eval_case_from_row(row)


# ---------------------------------------------------------------------------
# 反馈更新（状态流转 + 沉淀回归用例）
# ---------------------------------------------------------------------------
def _build_feedback_eval_case(
    con,
    feedback_row: Any,
    qa_row: Any,
    feedback_id: int,
    payload: dict[str, Any],
    now: str,
) -> str:
    plan = _loads(qa_row["plan_json"], None)
    if not isinstance(plan, dict):
        answer = _loads(qa_row["answer_json"], {})
        plan = answer.get("plan_used") if isinstance(answer, dict) else None
    if not isinstance(plan, dict):
        plan = {}

    sort_obj = plan.get("sort") if isinstance(plan.get("sort"), dict) else {}
    direction = sort_obj.get("direction") if isinstance(sort_obj, dict) else None
    expected_sort = f"value_{direction}" if direction in ("asc", "desc") else None

    data: dict[str, Any] = {
        "question": str(qa_row["question"] or "").strip(),
        "expected_behavior": "ask",
        "expected_intent": plan.get("intent") or "ask_metric",
        "expected_metric_id": plan.get("metric_id"),
        "expected_candidates": [],
        "expected_terms": [],
        "expected_dimensions": list(plan.get("dimensions") or []),
        "expected_filters": list(plan.get("filters") or []),
        "expected_time_range": plan.get("time_range"),
        "expected_granularity": plan.get("granularity"),
        "expected_limit": plan.get("limit"),
        "expected_sort": expected_sort,
        "active": True,
    }
    note_parts: list[str] = []
    if feedback_row["correct_value"]:
        note_parts.append(f"正确值：{feedback_row['correct_value']}")
    if feedback_row["note"]:
        note_parts.append(f"说明：{feedback_row['note']}")
    data["expected_note"] = "；".join(note_parts) if note_parts else None
    data["expected_answer"] = None
    data["expected_sql"] = None

    override = payload.get("expected_override")
    if override is not None:
        if not isinstance(override, dict):
            raise _validation_error("expected_override 必须是对象")
        for key, value in override.items():
            if key not in _CASE_FIELDS or key in ("question", "active"):
                raise _validation_error(f"expected_override 包含不支持的字段：{key}")
            data[key] = _normalize_case_field(key, value)

    raw_case_id = payload.get("eval_case_id")
    if raw_case_id is not None and str(raw_case_id).strip() != "":
        case_id = str(raw_case_id).strip()
        if not _CASE_ID_RE.match(case_id):
            raise _validation_error(
                f"eval_case_id 非法：{case_id!r}（字母数字下划线/短横线，1~64 字符）"
            )
    else:
        case_id = f"fb_{feedback_id}"
    exists = con.execute("SELECT 1 FROM eval_cases WHERE id = ?", [case_id]).fetchone()
    if exists is not None:
        raise _err("EVAL_CASE_EXISTS", f"评测用例 ID 已存在：{case_id}", 409)
    _insert_eval_case(
        con, case_id=case_id, data=data, source="feedback", feedback_id=feedback_id, now=now
    )
    return case_id


def update_feedback(feedback_id: int, payload: dict[str, Any]) -> dict[str, Any]:
    if not isinstance(payload, dict):
        raise _validation_error("反馈更新请求体必须是 JSON 对象")

    # 未知字段忽略（不阻断部分更新语义）

    if "status" in payload and payload["status"] not in FEEDBACK_STATUSES:
        raise _validation_error(
            f"status 非法：{payload['status']!r}（仅支持 {'/'.join(FEEDBACK_STATUSES)}）"
        )
    if "error_type" in payload:
        _validate_error_type(payload.get("error_type"), required=False)
    for key in ("resolution_note", "note", "correct_value"):
        if key in payload and payload[key] is not None and not isinstance(payload[key], str):
            raise _validation_error(f"{key} 必须是字符串或 null")
    if "create_eval_case" in payload and payload["create_eval_case"] is not None:
        if not isinstance(payload["create_eval_case"], bool):
            raise _validation_error("create_eval_case 必须是布尔值")
    if "eval_case_id" in payload and payload["eval_case_id"] is not None:
        if not isinstance(payload["eval_case_id"], str) or not payload["eval_case_id"].strip():
            raise _validation_error("eval_case_id 必须是非空字符串")
    if "expected_override" in payload and payload["expected_override"] is not None:
        if not isinstance(payload["expected_override"], dict):
            raise _validation_error("expected_override 必须是对象")

    ensure_ready()
    now = storage.now_iso()
    con = storage.get_meta_conn()
    try:
        ensure_schema(con)
        row = con.execute(
            "SELECT f.*, q.question AS question FROM feedback f "
            "LEFT JOIN qa_history q ON q.id = f.qa_id WHERE f.id = ?",
            [int(feedback_id)],
        ).fetchone()
        if row is None:
            raise _err("FEEDBACK_NOT_FOUND", f"反馈不存在：{feedback_id}", 404)

        new_status = payload["status"] if "status" in payload else row["status"]
        existing_note = row["resolution_note"]
        if "resolution_note" in payload:
            candidate_note = payload["resolution_note"]
        else:
            candidate_note = existing_note
        if new_status in ("fixed", "rejected"):
            if candidate_note is None or not str(candidate_note).strip():
                if existing_note is not None and str(existing_note).strip():
                    candidate_note = existing_note
                else:
                    raise _err(
                        "RESOLUTION_NOTE_REQUIRED",
                        f"置为 {new_status} 时必须填写处理说明 resolution_note",
                        400,
                    )

        new_error_type = (
            payload["error_type"] if "error_type" in payload else row["error_type"]
        )
        new_note = payload["note"] if "note" in payload else row["note"]
        new_correct = (
            payload["correct_value"] if "correct_value" in payload else row["correct_value"]
        )
        new_regression = row["regression_case_id"]

        if payload.get("create_eval_case") is True:
            if row["regression_case_id"]:
                raise _err(
                    "EVAL_CASE_EXISTS",
                    f"该反馈已沉淀为回归评测用例：{row['regression_case_id']}",
                    409,
                )
            qa_row = con.execute(
                "SELECT * FROM qa_history WHERE id = ?", [row["qa_id"]]
            ).fetchone()
            if qa_row is None:
                raise _err("QA_NOT_FOUND", f"问答历史不存在：{row['qa_id']}", 404)
            new_regression = _build_feedback_eval_case(
                con, row, qa_row, int(feedback_id), payload, now
            )

        con.execute(
            "UPDATE feedback SET status = ?, resolution_note = ?, error_type = ?, note = ?, "
            "correct_value = ?, regression_case_id = ?, updated_at = ? WHERE id = ?",
            (
                new_status,
                candidate_note,
                new_error_type,
                new_note,
                new_correct,
                new_regression,
                now,
                int(feedback_id),
            ),
        )
        con.commit()
        updated = con.execute(
            "SELECT f.*, q.question AS question FROM feedback f "
            "LEFT JOIN qa_history q ON q.id = f.qa_id WHERE f.id = ?",
            [int(feedback_id)],
        ).fetchone()
    except Exception:
        con.rollback()
        raise
    finally:
        con.close()
    return _feedback_from_row(updated, updated["question"])


__all__ = [
    "ERROR_TYPES",
    "FEEDBACK_STATUSES",
    "BEHAVIORS",
    "ensure_schema",
    "ensure_ready",
    "create_feedback",
    "list_feedback",
    "update_feedback",
    "list_eval_cases",
    "get_eval_case",
    "create_eval_case",
    "update_eval_case",
    "sync_seed_cases",
]
