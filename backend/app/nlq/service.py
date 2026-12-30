"""AI 问数编排服务（CONTRACT §4.4 / §5.4 / §7）。

对外导出（B4 评测直接 import，签名固定）：
    ask_question(question: str, mode: str = "auto") -> dict
    get_answer(qa_id: int) -> dict | None
    list_history(limit=20, offset=0, answer_type=None, feedback_status=None) -> dict
"""
from __future__ import annotations

import json
import time
from datetime import date
from typing import Any

from .. import storage
from ..api.errors import ApiError
from ..llm import LLMCallError, LLMResponseFormatError, get_provider
from . import catalog, explain, executor, parser_llm, parser_rule, terms as terms_mod, validator
from .compiler import compile_sql
from .textutil import is_number
from .time_range import describe_time_range, get_as_of_date

_MAX_QUESTION_LEN = 500
_PERIOD_LABELS = {"day": "日期", "month": "月份", "quarter": "季度", "year": "年份"}


# 任务约定的内部辅助别名（幂等种子化）
_ensure_metrics_seeded = catalog.ensure_metrics_seeded


# ---------------------------------------------------------------------------
# 小工具
# ---------------------------------------------------------------------------
def _load_guardrails() -> dict[str, Any]:
    try:
        con = storage.get_meta_conn()
        try:
            return storage.get_guardrail_settings(con)
        finally:
            con.close()
    except Exception:
        return {"query_timeout_s": 15, "max_rows": 1000}


def _round_value(value: Any, precision: int | None) -> Any:
    if not is_number(value):
        return value
    if precision is None:
        return value
    try:
        p = max(0, int(precision))
        rounded = round(float(value), p)
    except (TypeError, ValueError):
        return value
    if p == 0 and float(rounded).is_integer():
        return int(rounded)
    return rounded


def _format_number(value: Any, precision: int | None) -> str:
    if value is None:
        return "无有效数据"
    if not is_number(value):
        return str(value)
    p = 0 if precision is None else max(0, int(precision))
    try:
        f = float(value)
    except (TypeError, ValueError):
        return str(value)
    if p == 0:
        return str(int(round(f)))
    return f"{f:.{p}f}"


def _format_with_unit(value: Any, precision: int | None, unit: str | None) -> str:
    if value is None:
        return "无有效数据"
    num_s = _format_number(value, precision)
    if unit == "%":
        return f"{num_s}%"
    if unit:
        return f"{num_s} {unit}"
    return num_s


def _short_time_label(time_range: dict | None) -> str:
    if not time_range:
        return "全部时间"
    t = time_range.get("type")
    if t == "last_month":
        return "上个月"
    if t == "this_month":
        return "本月"
    if t == "this_year":
        return "今年"
    if t == "last_n_months":
        return f"最近{time_range.get('n')}个月"
    if t == "custom":
        return f"{time_range.get('start')}至{time_range.get('end')}"
    return ""


def _filter_desc(metric: dict[str, Any], filters: list[dict[str, Any]]) -> str:
    if not filters:
        return ""
    dims = {
        d.get("code"): d
        for d in (metric.get("dimensions") or [])
        if isinstance(d, dict) and d.get("code")
    }
    parts: list[str] = []
    for f in filters:
        dim = dims.get(f.get("field"), {})
        name = dim.get("name") or f.get("field")
        val = f.get("value")
        if isinstance(val, list):
            val_s = "、".join(str(v) for v in val)
        else:
            val_s = str(val)
        if f.get("op") in ("ne", "not_in"):
            parts.append(f"排除{name}「{val_s}」")
        else:
            parts.append(f"{name}「{val_s}」")
    return "、".join(parts)


def _dim_label(dim: dict[str, Any], row: dict[str, Any]) -> str | None:
    code = dim.get("code")
    if dim.get("label_field"):
        val = row.get(f"{code}_name")
        if val is not None:
            return str(val)
    val = row.get(code)
    return None if val is None else str(val)


def _build_summary(
    *,
    metric: dict[str, Any],
    plan: dict[str, Any],
    rows: list[dict[str, Any]],
    row_count: int,
    truncated: bool,
    today: date,
) -> str:
    precision = metric.get("precision")
    unit = metric.get("unit")
    time_desc = describe_time_range(plan.get("time_range"), today=today)
    fdesc = _filter_desc(metric, plan.get("filters") or [])
    prefix = time_desc + (fdesc if fdesc else "")
    metric_name = metric.get("name") or "指标"
    dims = [
        d
        for d in (metric.get("dimensions") or [])
        if isinstance(d, dict) and d.get("code") in (plan.get("dimensions") or [])
    ]
    dim_order = plan.get("dimensions") or []
    dims_sorted = sorted(
        dims, key=lambda d: dim_order.index(d["code"]) if d["code"] in dim_order else 999
    )
    granularity = plan.get("granularity")

    if not dims_sorted and not granularity:
        if row_count == 0:
            return f"{prefix}{metric_name}查询结果为空（0 行）。"
        value = rows[0].get("value") if rows else None
        if value is None:
            return f"{prefix}{metric_name}暂无有效数据（结果为 NULL）。"
        return f"{prefix}{metric_name}为 {_format_with_unit(value, precision, unit)}。"

    if row_count == 0:
        return f"{prefix}{metric_name}查询结果为空（0 行）。"

    # 分组描述
    if granularity and not dims_sorted:
        group_desc = f"按{_PERIOD_LABELS.get(granularity, '周期')}统计的"
    elif granularity and dims_sorted:
        dim_names = "、".join(str(d.get("name") or d.get("code")) for d in dims_sorted)
        group_desc = f"按{_PERIOD_LABELS.get(granularity, '周期')}和{dim_names}分组的"
    else:
        group_desc = "、".join(f"各{d.get('name') or d.get('code')}" for d in dims_sorted)
    if fdesc and dims_sorted:
        prefix = time_desc

    items: list[str] = []
    max_show = 5
    for row in rows[:max_show]:
        parts: list[str] = []
        if granularity:
            parts.append(str(row.get("period")) if row.get("period") is not None else "（空）")
        for dim in dims_sorted:
            label = _dim_label(dim, row)
            parts.append(label if label is not None else "（空）")
        label_s = " ".join(parts) if parts else "全部"
        val_s = _format_with_unit(row.get("value"), precision, unit)
        items.append(f"{label_s} {val_s}")
    items_s = "、".join(items)
    if row_count > max_show:
        items_s += "、……"

    null_groups = 0
    if dims_sorted:
        primary = dims_sorted[0]
        for row in rows:
            if _dim_label(primary, row) is None:
                null_groups += 1

    suffix = f"（共 {row_count} 组"
    if dims_sorted and null_groups:
        suffix += f"，含{dims_sorted[0].get('name') or dims_sorted[0].get('code')}为空的 {null_groups} 组"
    suffix += "）"
    return f"{prefix}{group_desc}{metric_name}如下：{items_s}{suffix}。"


def _suggest_chart(
    *,
    metric: dict[str, Any],
    plan: dict[str, Any],
    row_count: int,
    today: date,
) -> dict[str, Any]:
    dims = plan.get("dimensions") or []
    granularity = plan.get("granularity")
    time_short = _short_time_label(plan.get("time_range"))
    dim_names = []
    for code in dims:
        dim = next(
            (d for d in (metric.get("dimensions") or []) if isinstance(d, dict) and d.get("code") == code),
            {},
        )
        dim_names.append(f"各{dim.get('name') or code}")
    title = f"{time_short}{''.join(dim_names)}{metric.get('name') or ''}"

    if row_count == 0:
        return {"type": "table", "x": None, "y": None, "title": title}
    if not dims and not granularity and row_count == 1:
        return {"type": "metric", "x": None, "y": "value", "title": title}
    if granularity:
        return {"type": "line", "x": "period", "y": "value", "title": title}
    if len(dims) == 1 and not granularity:
        code = dims[0]
        dim = next(
            (d for d in (metric.get("dimensions") or []) if isinstance(d, dict) and d.get("code") == code),
            {},
        )
        x = f"{code}_name" if dim.get("label_field") else code
        return {"type": "bar", "x": x, "y": "value", "title": title}
    return {"type": "table", "x": None, "y": None, "title": title}


def _build_validation(
    *,
    row_count: int,
    fixed_filter_messages: list[str],
    elapsed_ms: int,
    max_rows_applied: bool,
    ok_exec: bool = True,
    failure_message: str | None = None,
) -> dict[str, Any]:
    non_empty = row_count > 0
    if ok_exec:
        filter_ok = True
    else:
        filter_ok = False
    if fixed_filter_messages:
        filter_msg = f"口径固定过滤（{'；'.join(fixed_filter_messages)}）已注入生成 SQL"
    else:
        filter_msg = "口径无固定过滤条件"
    if not ok_exec and failure_message:
        filter_msg = failure_message
        non_empty_msg = f"查询执行失败：{failure_message}"
    elif non_empty:
        non_empty_msg = f"返回 {row_count} 行结果"
    else:
        non_empty_msg = "查询结果为空（0 行）"
    return {
        "non_empty": bool(non_empty),
        "row_count": row_count,
        "filter_satisfied": bool(filter_ok),
        "ok": bool(non_empty and filter_ok),
        "checks": [
            {"name": "non_empty", "ok": bool(non_empty), "message": non_empty_msg},
            {"name": "filter_satisfied", "ok": bool(filter_ok), "message": filter_msg},
        ],
        "elapsed_ms": int(elapsed_ms),
        "max_rows_applied": bool(max_rows_applied),
    }


def _candidate_from_metric(metric: dict[str, Any]) -> dict[str, Any]:
    return parser_rule._build_candidate(metric)


def _build_clarification(
    plan: dict[str, Any],
    metrics_all: dict[str, dict[str, Any]],
    rule_clarification: dict[str, Any] | None,
) -> dict[str, Any]:
    amb = plan.get("ambiguity") or {}
    if rule_clarification:
        clar = {
            "question": str(rule_clarification.get("question") or ""),
            "reason": rule_clarification.get("reason") or amb.get("reason") or "unsupported",
            "candidates": list(rule_clarification.get("candidates") or []),
        }
    else:
        reason = amb.get("reason")
        if reason not in validator.AMBIGUITY_REASONS:
            if plan.get("intent") == "other":
                reason = "unsupported"
            elif amb.get("candidates"):
                reason = "multiple_metrics"
            else:
                reason = "unsupported"
        candidates: list[dict[str, Any]] = []
        for c in amb.get("candidates") or []:
            mid = c.get("metric_id")
            m = metrics_all.get(mid)
            if m is not None:
                full = _candidate_from_metric(m)
                if c.get("reason"):
                    full["reason"] = c["reason"]
                candidates.append(full)
            else:
                candidates.append(
                    {
                        "metric_id": mid,
                        "name": c.get("name") or mid,
                        "time_field": None,
                        "definition_summary": "",
                        "reason": c.get("reason") or "",
                    }
                )
        q = str(amb.get("question") or "").strip()
        if not q:
            if candidates:
                q = f"您具体想看哪个口径：{'、'.join(str(c['name']) for c in candidates)}？"
            else:
                q = (
                    "抱歉，暂时无法理解该问题或演示库不包含相关数据，"
                    "请补充想查询的口径（如办件量、办结量、超期率等）或换个说法。"
                )
        clar = {"question": q, "reason": reason, "candidates": candidates}

    if not clar.get("question"):
        clar["question"] = "请补充您想查询的具体口径或换个说法。"
    if not plan.get("ambiguity"):
        plan["ambiguity"] = {"detected": True, "question": clar["question"], "candidates": []}
    plan["ambiguity"]["detected"] = True
    if not plan["ambiguity"].get("question"):
        plan["ambiguity"]["question"] = clar["question"]
    if not plan["ambiguity"].get("candidates") and clar["candidates"]:
        plan["ambiguity"]["candidates"] = [
            {"metric_id": c.get("metric_id"), "name": c.get("name"), "reason": c.get("reason") or ""}
            for c in clar["candidates"]
        ]
    if "reason" not in plan["ambiguity"]:
        plan["ambiguity"]["reason"] = clar["reason"]
    return clar


def _polish_summary(
    provider,
    question: str,
    metric_name: str,
    summary: str,
) -> tuple[str, str | None]:
    if provider is None:
        return summary, None
    try:
        rewritten = parser_llm.polish_summary_with_llm(provider, question, metric_name, summary)
    except Exception:
        return summary, "LLM 摘要润色失败，已保留规则摘要"
    if not rewritten:
        return summary, "LLM 摘要润色结果为空，已保留规则摘要"
    if not parser_llm.numbers_consistent(summary, rewritten):
        return summary, "LLM 摘要润色未通过数字一致性校验，已保留规则摘要"
    return rewritten, None


# ---------------------------------------------------------------------------
# 持久化
# ---------------------------------------------------------------------------
def _persist_answer(
    *,
    answer: dict[str, Any],
    mode: str,
    metric_ids: list[str],
    plan: dict[str, Any],
    sql: str | None,
    answer_type: str,
    intent: str,
    parser_name: str,
    latency_ms: int,
    created_at: str,
) -> int:
    con = storage.get_meta_conn()
    try:
        cur = con.execute(
            "INSERT INTO qa_history (question, mode, answer_type, intent, plan_json, sql, "
            "answer_json, metric_ids_json, validation_json, parser, latency_ms, feedback_status, created_at) "
            "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (
                answer["question"],
                mode,
                answer_type,
                intent,
                json.dumps(plan, ensure_ascii=False) if plan is not None else None,
                sql,
                "{}",
                json.dumps(metric_ids, ensure_ascii=False),
                json.dumps(answer.get("validation"), ensure_ascii=False)
                if answer.get("validation") is not None
                else None,
                parser_name,
                latency_ms,
                None,
                created_at,
            ),
        )
        qa_id = int(cur.lastrowid)
        con.commit()
        answer["id"] = qa_id
        con.execute(
            "UPDATE qa_history SET answer_json = ? WHERE id = ?",
            (json.dumps(answer, ensure_ascii=False), qa_id),
        )
        con.commit()
        return qa_id
    except Exception:
        con.rollback()
        raise
    finally:
        con.close()


# ---------------------------------------------------------------------------
# 对外 API（B4 评测直接调用）
# ---------------------------------------------------------------------------
def ask_question(question: str, mode: str = "auto") -> dict:
    """完整问数链路：解析→校验→（反问/概念解释/编译执行）→答案组装→写 qa_history。"""
    if not isinstance(question, str):
        raise ApiError("EMPTY_QUESTION", "问题不能为空", 400)
    q_stripped = question.strip()
    if not q_stripped:
        raise ApiError("EMPTY_QUESTION", "问题不能为空", 400)
    if len(q_stripped) > _MAX_QUESTION_LEN:
        raise ApiError("VALIDATION_ERROR", f"问题长度不能超过 {_MAX_QUESTION_LEN} 字符", 422)

    mode_val = (mode or "auto").strip() if isinstance(mode, str) else ""
    if mode_val not in ("auto", "rule", "llm"):
        raise ApiError("VALIDATION_ERROR", "mode 只能是 auto / rule / llm", 422)

    start = time.perf_counter()
    today = get_as_of_date()
    as_of_str = today.isoformat()
    guardrails = _load_guardrails()

    catalog.ensure_metrics_seeded()
    all_metrics = catalog.load_all_metrics()
    active_metrics = [m for m in all_metrics.values() if m.get("status") == "active"]
    active_by_id = {m["id"]: m for m in active_metrics}
    glossary = catalog.load_glossary()

    warnings: list[str] = []
    provider = None
    if mode_val in ("auto", "llm"):
        provider = get_provider()

    if mode_val == "llm" and provider is None:
        raise ApiError(
            "LLM_NOT_CONFIGURED",
            "未配置 LLM（provider=none 或缺少 base_url/model），无法使用 mode=llm；请先在设置页配置或改用规则模式",
            400,
        )

    parser_name = "rule"
    rule_clarification: dict[str, Any] | None = None
    explain_terms: list[dict[str, Any]] = []
    raw_plan: dict[str, Any] | None = None

    if mode_val == "rule":
        parsed = parser_rule.parse_rule_question(q_stripped, active_metrics, glossary, today)
        raw_plan = parsed["plan"]
        rule_clarification = parsed.get("clarification")
        explain_terms = parsed.get("explain_terms") or []
        warnings.extend(parsed.get("warnings") or [])
        parser_name = "rule"
    elif mode_val == "llm":
        try:
            llm_plan = parser_llm.parse_plan_with_llm(
                provider, q_stripped, active_metrics, glossary, today
            )
            raw_plan = validator.normalize_plan(llm_plan, all_metrics, today=today)
            parser_name = "llm"
        except (LLMCallError, LLMResponseFormatError, validator.PlanValidationError) as exc:
            msg = getattr(exc, "message", None) or str(exc)
            raise ApiError("LLM_CALL_FAILED", f"LLM 调用失败：{msg}", 502) from exc
        if raw_plan.get("intent") == "explain_concept":
            explain_terms = terms_mod.extract_explain_terms(q_stripped, glossary, active_metrics)
    else:  # auto
        if provider is not None:
            try:
                llm_plan = parser_llm.parse_plan_with_llm(
                    provider, q_stripped, active_metrics, glossary, today
                )
                raw_plan = validator.normalize_plan(llm_plan, all_metrics, today=today)
                parser_name = "llm"
                if raw_plan.get("intent") == "explain_concept":
                    explain_terms = terms_mod.extract_explain_terms(
                        q_stripped, glossary, active_metrics
                    )
            except (LLMCallError, LLMResponseFormatError, validator.PlanValidationError) as exc:
                if isinstance(exc, LLMCallError):
                    warnings.append("LLM 调用失败，已回退规则模式")
                else:
                    warnings.append("LLM 解析结果无效，已回退规则模式")
                raw_plan = None
                parser_name = "rule"
        if raw_plan is None:
            parsed = parser_rule.parse_rule_question(q_stripped, active_metrics, glossary, today)
            raw_plan = parsed["plan"]
            rule_clarification = parsed.get("clarification")
            explain_terms = parsed.get("explain_terms") or []
            warnings.extend(parsed.get("warnings") or [])
            parser_name = "rule"

    if parser_name == "rule":
        # 规则解析也走同一套校验与规范化（确保 plan_used 结构一致）
        try:
            plan = validator.normalize_plan(raw_plan, all_metrics, today=today)
        except validator.PlanValidationError as exc:
            raise ApiError(exc.code if exc.code != "INVALID_PLAN" else "VALIDATION_ERROR", exc.message, exc.status_code) from exc
    else:
        plan = raw_plan
    plan["parser"] = parser_name
    plan["as_of_date"] = as_of_str

    # ---- 分支组装答案 ----
    answer_type = "answer"
    summary = ""
    table = None
    chart = None
    generated_sql = None
    validation = None
    clarification = None
    explanation = None
    metric_cards: list[dict[str, Any]] = []
    metric_ids: list[str] = []
    created_at = storage.now_iso()

    if plan["intent"] == "explain_concept":
        if not explain_terms:
            explain_terms = terms_mod.extract_explain_terms(q_stripped, glossary, active_metrics)
        exp = explain.build_explanation(q_stripped, explain_terms, active_by_id, today)
        summary = exp["summary"]
        explanation = exp["explanation"]
        metric_cards = exp["metric_cards"]
        metric_ids = list(explanation.get("cited_metric_ids") or [])
        answer_type = "answer"
    elif plan["intent"] == "ask_metric" and not plan["ambiguity"]["detected"]:
        metric = active_by_id.get(plan["metric_id"]) or all_metrics.get(plan["metric_id"])
        if metric is None or metric.get("status") != "active":
            raise ApiError("METRIC_NOT_FOUND", f"口径不存在：{plan.get('metric_id')}", 400)
        compiled = compile_sql(metric, plan, guardrails=guardrails, today=today)
        columns = compiled["columns"]
        column_names = compiled["column_names"]
        effective_limit = compiled["effective_limit"]
        max_rows = compiled["max_rows"]
        plan_limit = compiled["plan_limit"]
        generated_sql = compiled["sql"]
        metric_cards = [metric]
        metric_ids = [metric["id"]]

        exec_error: str | None = None
        exec_elapsed_ms = 0
        raw_rows: list[list[Any]] = []
        try:
            exec_res = executor.execute_readonly_sql(
                generated_sql,
                timeout_s=guardrails.get("query_timeout_s", 15),
            )
            raw_rows = exec_res["rows"]
            exec_elapsed_ms = int(exec_res.get("elapsed_ms") or 0)
        except ApiError as exc:
            if exc.code in ("SQL_TIMEOUT", "SQL_EXECUTION_ERROR"):
                exec_error = exc.message
            else:
                raise

        if exec_error is not None:
            table = {"columns": columns, "rows": [], "row_count": 0, "truncated": False}
            chart = _suggest_chart(metric=metric, plan=plan, row_count=0, today=today)
            validation = _build_validation(
                row_count=0,
                fixed_filter_messages=compiled["fixed_filter_messages"],
                elapsed_ms=exec_elapsed_ms,
                max_rows_applied=False,
                ok_exec=False,
                failure_message=exec_error,
            )
            summary = f"{metric.get('name') or '指标'}查询执行失败：{exec_error}。"
            warnings.append(exec_error)
            answer_type = "answer"
        else:
            truncated = len(raw_rows) > effective_limit
            raw_rows = raw_rows[:effective_limit]
            precision = metric.get("precision")
            value_index = len(column_names) - 1
            rows: list[dict[str, Any]] = []
            for raw_row in raw_rows:
                row_dict: dict[str, Any] = {}
                for i, name in enumerate(column_names):
                    val = raw_row[i] if i < len(raw_row) else None
                    if i == value_index:
                        val = _round_value(val, precision)
                    elif isinstance(val, (int, float)) and not isinstance(val, bool):
                        # 维度编码/标签保持原样；极端情况下数值维度不做特殊处理
                        pass
                    row_dict[name] = val
                rows.append(row_dict)
            row_count = len(rows)
            table = {
                "columns": columns,
                "rows": rows,
                "row_count": row_count,
                "truncated": bool(truncated),
            }
            chart = _suggest_chart(metric=metric, plan=plan, row_count=row_count, today=today)
            max_rows_applied = bool(truncated and (plan_limit is None or plan_limit >= max_rows))
            validation = _build_validation(
                row_count=row_count,
                fixed_filter_messages=compiled["fixed_filter_messages"],
                elapsed_ms=exec_elapsed_ms,
                max_rows_applied=max_rows_applied,
                ok_exec=True,
            )
            summary = _build_summary(
                metric=metric,
                plan=plan,
                rows=rows,
                row_count=row_count,
                truncated=truncated,
                today=today,
            )
            if max_rows_applied:
                warnings.append(f"结果已按 max_rows={max_rows} 截断")
            elif truncated:
                warnings.append(f"结果已按 limit={plan_limit} 截断")
            if parser_name == "llm" and provider is not None:
                summary, polish_warn = _polish_summary(
                    provider, q_stripped, metric.get("name") or "", summary
                )
                if polish_warn:
                    warnings.append(polish_warn)
            answer_type = "answer"
    else:
        # 歧义反问 / 无法理解
        answer_type = "clarification"
        clarification = _build_clarification(plan, all_metrics, rule_clarification)
        plan["ambiguity"]["detected"] = True
        summary = clarification["question"]
        metric_ids = [
            str(c["metric_id"]) for c in clarification["candidates"] if c.get("metric_id")
        ]
        answer_type = "clarification"

    latency_ms = max(0, int((time.perf_counter() - start) * 1000))

    answer: dict[str, Any] = {
        "id": None,
        "question": q_stripped,
        "mode": mode_val,
        "answer_type": answer_type,
        "intent": plan["intent"],
        "parser": plan["parser"],
        "plan_used": plan,
        "metric_cards": metric_cards,
        "summary": summary,
        "table": table,
        "chart": chart,
        "generated_sql": generated_sql,
        "validation": validation,
        "clarification": clarification,
        "explanation": explanation,
        "latency_ms": latency_ms,
        "feedback_status": None,
        "warnings": warnings,
        "created_at": created_at,
        "as_of_date": as_of_str,
    }
    _persist_answer(
        answer=answer,
        mode=mode_val,
        metric_ids=metric_ids,
        plan=plan,
        sql=generated_sql,
        answer_type=answer_type,
        intent=plan["intent"],
        parser_name=plan["parser"],
        latency_ms=latency_ms,
        created_at=created_at,
    )
    return answer


def get_answer(qa_id: int) -> dict | None:
    """读取 qa_history 还原完整 NLQAnswer（含最新 feedback_status）。"""
    try:
        qa_id_int = int(qa_id)
    except (TypeError, ValueError):
        return None
    con = storage.get_meta_conn()
    try:
        row = con.execute("SELECT * FROM qa_history WHERE id = ?", (qa_id_int,)).fetchone()
    finally:
        con.close()
    if row is None:
        return None
    try:
        answer = json.loads(row["answer_json"] or "{}")
        if not isinstance(answer, dict):
            answer = {}
    except Exception:
        answer = {}
    answer["id"] = row["id"]
    answer.setdefault("question", row["question"])
    answer.setdefault("mode", row["mode"])
    answer.setdefault("answer_type", row["answer_type"])
    answer.setdefault("intent", row["intent"])
    answer.setdefault("parser", row["parser"])
    answer.setdefault("latency_ms", row["latency_ms"])
    answer.setdefault("created_at", row["created_at"])
    answer["feedback_status"] = row["feedback_status"]
    return answer


def list_history(
    limit: int = 20,
    offset: int = 0,
    answer_type: str | None = None,
    feedback_status: str | None = None,
) -> dict:
    """问答历史列表（按 id 降序，支持 answer_type / feedback_status 过滤）。"""
    try:
        limit_val = int(limit)
    except (TypeError, ValueError):
        limit_val = 20
    limit_val = max(1, min(100, limit_val))
    try:
        offset_val = max(0, int(offset))
    except (TypeError, ValueError):
        offset_val = 0

    where: list[str] = []
    params: list[Any] = []
    if answer_type is not None:
        if answer_type not in ("answer", "clarification"):
            raise ApiError("VALIDATION_ERROR", "answer_type 只能是 answer 或 clarification", 422)
        where.append("answer_type = ?")
        params.append(answer_type)
    if feedback_status is not None:
        if feedback_status not in ("up", "down"):
            raise ApiError("VALIDATION_ERROR", "feedback_status 只能是 up 或 down", 422)
        where.append("feedback_status = ?")
        params.append(feedback_status)
    where_sql = (" WHERE " + " AND ".join(where)) if where else ""

    con = storage.get_meta_conn()
    try:
        total = int(con.execute(f"SELECT COUNT(*) FROM qa_history{where_sql}", params).fetchone()[0])
        rows = con.execute(
            f"SELECT * FROM qa_history{where_sql} ORDER BY id DESC LIMIT ? OFFSET ?",
            [*params, limit_val, offset_val],
        ).fetchall()
    finally:
        con.close()

    items: list[dict[str, Any]] = []
    for row in rows:
        try:
            answer_obj = json.loads(row["answer_json"] or "{}")
            if not isinstance(answer_obj, dict):
                answer_obj = {}
        except Exception:
            answer_obj = {}
        try:
            metric_ids = json.loads(row["metric_ids_json"] or "[]")
            if not isinstance(metric_ids, list):
                metric_ids = []
        except Exception:
            metric_ids = []
        summary = answer_obj.get("summary")
        if not isinstance(summary, str):
            summary = ""
        items.append(
            {
                "id": row["id"],
                "question": row["question"],
                "answer_type": row["answer_type"],
                "intent": row["intent"],
                "parser": row["parser"],
                "metric_ids": metric_ids,
                "summary": summary,
                "latency_ms": row["latency_ms"],
                "feedback_status": row["feedback_status"],
                "created_at": row["created_at"],
            }
        )
    return {"items": items, "total": total}
