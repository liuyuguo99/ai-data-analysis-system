"""评测引擎（CONTRACT §4.6 / §5.7.3 / §10.2）：语义层评测 + 裸 LLM 直接写 SQL 基线。

对外入口：
    run_evaluation(payload: dict | None = None) -> dict   # EvalRun（同步执行并持久化 eval_runs）
    list_eval_runs(limit=20, offset=0) -> dict
    get_eval_run(run_id: int) -> dict

- 语义层：对每条用例调用与 /api/nlq/ask 相同的问数管线（mode 默认 rule，provider=none 可跑），
  按 §10.2 判定 ask / clarify / explain；
- 裸 LLM 基线：仅当请求 baseline=true 且已配置模型（app.llm.get_provider）时运行；
  未配置模型时 baseline_status="skipped" 且基线数字为 null（不编造）；
  提示词仅包含库表结构摘要与问题，不给口径定义；模型输出 SQL 经只读护栏执行后与期望结果对比。
"""
from __future__ import annotations

import json
import math
import re
import time
from typing import Any

from .. import storage
from ..api.errors import ApiError
from ..llm import get_provider
from ..nlq import catalog as nlq_catalog
from ..nlq import service as nlq_service
from ..nlq.executor import execute_readonly_sql, validate_read_only_sql
from ..nlq.time_range import get_as_of_date, resolve_time_range
from . import service as fb_service

EVAL_MODES = ("rule", "auto", "llm")
RESULT_ABS_TOL = 0.01
RESULT_REL_TOL = 1e-4
BASELINE_MAX_ROWS = 200_000

_BASELINE_SYSTEM_PROMPT = (
    "你是 DuckDB SQL 助手。请根据给定的库表结构摘要和用户问题，只输出一条 DuckDB 方言的只读 SELECT 查询语句，"
    "不要输出任何解释或 Markdown 代码块。只允许单条 SELECT / WITH 查询，禁止任何写操作或管理语句。"
    "请把指标结果列放在最后一列并命名为 value。"
)


# ---------------------------------------------------------------------------
# 基础工具
# ---------------------------------------------------------------------------
def _is_number(value: Any) -> bool:
    if isinstance(value, bool):
        return False
    try:
        return isinstance(value, (int, float)) and math.isfinite(float(value))
    except (TypeError, ValueError):
        return False


def _canon_scalar(value: Any) -> Any:
    if value is None:
        return None
    if isinstance(value, bool):
        return ("bool", value)
    if _is_number(value):
        return ("num", float(value))
    if isinstance(value, str):
        return ("str", value)
    return ("other", json.dumps(value, ensure_ascii=False, sort_keys=True, default=str))


def _norm_filter_value(value: Any) -> Any:
    if isinstance(value, str):
        return value.strip().lower()
    if isinstance(value, (list, tuple)):
        items = [_norm_filter_value(v) for v in value]
        return tuple(sorted(items, key=lambda x: str(x)))
    if isinstance(value, bool) or value is None:
        return value
    if isinstance(value, (int, float)):
        return float(value)
    if isinstance(value, dict):
        return json.dumps(value, ensure_ascii=False, sort_keys=True)
    return str(value)


def _norm_filters(filters: Any) -> set[tuple[Any, Any, Any]]:
    out: set[tuple[Any, Any, Any]] = set()
    if not isinstance(filters, list):
        return out
    for f in filters:
        if not isinstance(f, dict):
            continue
        field = str(f.get("field") or "").strip().lower()
        op = str(f.get("op") or "").strip().lower()
        out.add((field, op, _norm_filter_value(f.get("value"))))
    return out


def _value_tolerance_equal(actual: Any, expected: Any) -> bool:
    """结果核对：数值容差 abs=0.01 或相对 1e-4，其余按规范值相等。"""
    if actual is None and expected is None:
        return True
    if actual is None or expected is None:
        return False
    if _is_number(actual) and _is_number(expected):
        fa, fb = float(actual), float(expected)
        return abs(fa - fb) <= RESULT_ABS_TOL or abs(fa - fb) <= RESULT_REL_TOL * abs(fb)
    return _canon_scalar(actual) == _canon_scalar(expected)


def _fmt_num(value: Any) -> str:
    if value is None:
        return "null"
    if isinstance(value, float):
        return f"{value:.6g}"
    return str(value)


# ---------------------------------------------------------------------------
# 期望答案解析与结果核对
# ---------------------------------------------------------------------------
def _expected_rows(expected: Any) -> tuple[list[str] | None, list[dict[str, Any]], str | None]:
    """解析 expected_answer：支持 {"columns": [names或{name}], "rows": [dict或list]}。"""
    if not isinstance(expected, dict):
        return None, [], "expected_answer 必须是对象（含 columns/rows）"
    raw_cols = expected.get("columns")
    cols: list[str] | None = None
    if isinstance(raw_cols, list) and raw_cols:
        cols = []
        for c in raw_cols:
            if isinstance(c, dict) and isinstance(c.get("name"), str):
                cols.append(c["name"])
            elif isinstance(c, str):
                cols.append(c)
        if not cols:
            cols = None
    raw_rows = expected.get("rows")
    if not isinstance(raw_rows, list):
        return None, [], "expected_answer 缺少 rows 数组"
    if cols is None:
        if raw_rows and isinstance(raw_rows[0], dict):
            cols = list(raw_rows[0].keys())
        else:
            return None, [], "expected_answer 缺少 columns 列定义"
    if "value" not in cols:
        return None, [], "expected_answer 缺少指标列 value"
    rows: list[dict[str, Any]] = []
    for r in raw_rows:
        if isinstance(r, dict):
            rows.append({c: r.get(c) for c in cols})
        elif isinstance(r, list):
            rows.append({c: (r[i] if i < len(r) else None) for i, c in enumerate(cols)})
        else:
            return None, [], "expected_answer.rows 元素格式非法"
    return cols, rows, None


def _compare_expected_answer(expected: Any, table: dict[str, Any]) -> tuple[bool, str]:
    cols, exp_rows, err = _expected_rows(expected)
    if err or cols is None:
        return False, err or "expected_answer 格式非法"
    raw_act_cols = table.get("columns")
    act_cols: list[str] = []
    if isinstance(raw_act_cols, list):
        for c in raw_act_cols:
            if isinstance(c, dict) and isinstance(c.get("name"), str):
                act_cols.append(c["name"])
            elif isinstance(c, str):
                act_cols.append(c)
    raw_act_rows = table.get("rows")
    if not isinstance(raw_act_rows, list):
        return False, "实际结果缺少 rows"
    if not act_cols:
        if raw_act_rows and isinstance(raw_act_rows[0], dict):
            act_cols = list(raw_act_rows[0].keys())
        else:
            return False, "实际结果缺少列定义"
    if "value" not in act_cols:
        return False, "实际结果缺少 value 列"
    act_rows: list[dict[str, Any]] = []
    for r in raw_act_rows:
        if isinstance(r, dict):
            act_rows.append({c: r.get(c) for c in act_cols})
        elif isinstance(r, list):
            act_rows.append({c: (r[i] if i < len(r) else None) for i, c in enumerate(act_cols)})
        else:
            return False, "实际结果 rows 元素格式非法"

    exp_keys = [c for c in cols if c != "value"]
    act_keys = [c for c in act_cols if c != "value"]
    if set(exp_keys) != set(act_keys):
        return False, f"结果列不一致：期望 {cols}，实际 {act_cols}"
    if len(act_rows) != len(exp_rows):
        return False, f"结果行数不一致：期望 {len(exp_rows)} 行，实际 {len(act_rows)} 行"

    def _key_of(row: dict[str, Any]) -> tuple[Any, ...]:
        return tuple(_canon_scalar(row.get(k)) for k in exp_keys)

    exp_map: dict[tuple[Any, ...], tuple[dict[str, Any], Any]] = {}
    for r in exp_rows:
        exp_map[_key_of(r)] = (r, r.get("value"))
    act_map: dict[tuple[Any, ...], Any] = {}
    for r in act_rows:
        act_map[_key_of(r)] = r.get("value")
    if set(exp_map.keys()) != set(act_map.keys()):
        missing = len([k for k in exp_map if k not in act_map])
        extra = len([k for k in act_map if k not in exp_map])
        return False, f"分组键不一致：缺少 {missing} 组，多余 {extra} 组"
    for k, (raw_row, ev) in exp_map.items():
        av = act_map[k]
        if not _value_tolerance_equal(av, ev):
            key_desc = json.dumps({c: raw_row.get(c) for c in exp_keys}, ensure_ascii=False, default=str)
            return False, f"指标值不一致（分组 {key_desc}）：期望 {_fmt_num(ev)}，实际 {_fmt_num(av)}"
    return True, f"结果与参考值一致（{len(exp_rows)} 行）"


# ---------------------------------------------------------------------------
# 概念解释核对
# ---------------------------------------------------------------------------
def _glossary_by_term() -> dict[str, dict[str, Any]]:
    out: dict[str, dict[str, Any]] = {}
    try:
        for g in nlq_catalog.load_glossary():
            term = g.get("term")
            if isinstance(term, str) and term:
                out[term] = g
    except Exception:  # noqa: BLE001
        pass
    return out


def _definition_key_points_ok(definition: str, summary: str) -> bool:
    definition = str(definition or "").strip()
    if not definition:
        return True
    if definition in summary:
        return True
    clauses = [
        c.strip()
        for c in re.split(r"[，。；：、（）()「」\s]+", definition)
        if len(c.strip()) >= 4
    ]
    if not clauses:
        return False
    hits = sum(1 for c in clauses if c in summary)
    need = max(1, math.ceil(len(clauses) * 0.3))
    return hits >= need


# ---------------------------------------------------------------------------
# 单条用例判定（§10.2）
# ---------------------------------------------------------------------------
def _derive_actual_behavior(answer: dict[str, Any]) -> str:
    if answer.get("intent") == "explain_concept":
        return "explain"
    if answer.get("answer_type") == "clarification":
        return "clarify"
    if answer.get("answer_type") == "answer" and answer.get("intent") == "ask_metric":
        return "ask"
    return "other"


def _base_result(case: dict[str, Any], answer: dict[str, Any] | None, latency_ms: int) -> dict[str, Any]:
    plan = (answer or {}).get("plan_used") or {}
    table = (answer or {}).get("table")
    row_count = table.get("row_count") if isinstance(table, dict) else None
    return {
        "case_id": case.get("id"),
        "question": case.get("question"),
        "expected_behavior": case.get("expected_behavior"),
        "actual_behavior": _derive_actual_behavior(answer) if answer else "error",
        "expected_metric_id": case.get("expected_metric_id"),
        "actual_metric_id": plan.get("metric_id") if isinstance(plan, dict) else None,
        "passed": False,
        "checks": [],
        "failure_reason": None,
        "qa_id": (answer or {}).get("id"),
        "actual_answer": {
            "answer_type": (answer or {}).get("answer_type"),
            "metric_id": plan.get("metric_id") if isinstance(plan, dict) else None,
            "row_count": row_count,
        },
        "latency_ms": latency_ms,
    }


def _finalize(result: dict[str, Any], checks: list[dict[str, Any]]) -> dict[str, Any]:
    result["checks"] = checks
    failed = [c for c in checks if not c["ok"]]
    result["passed"] = len(failed) == 0
    result["failure_reason"] = None if not failed else (failed[0].get("message") or failed[0].get("name"))
    return result


def _judge_ask(case: dict[str, Any], answer: dict[str, Any], result: dict[str, Any], today) -> dict[str, Any]:
    plan = answer.get("plan_used") or {}
    checks: list[dict[str, Any]] = []

    def add(name: str, ok: bool, fail_msg: str, pass_msg: str = "") -> None:
        checks.append({"name": name, "ok": bool(ok), "message": pass_msg if ok else fail_msg})

    ans_type = answer.get("answer_type")
    intent = answer.get("intent")
    add(
        "behavior",
        ans_type == "answer" and intent == "ask_metric",
        f"期望问数答案（answer/ask_metric），实际 {ans_type}/{intent}",
    )
    exp_mid = case.get("expected_metric_id")
    got_mid = plan.get("metric_id")
    add("metric_id", got_mid == exp_mid, f"期望口径 {exp_mid}，实际 {got_mid}")

    exp_dims = case.get("expected_dimensions") or []
    got_dims = plan.get("dimensions") or []
    add(
        "dimensions",
        set(got_dims) == set(exp_dims),
        f"期望维度 {sorted(set(exp_dims))}，实际 {sorted(set(got_dims))}",
    )

    exp_filters = case.get("expected_filters") or []
    got_filters = plan.get("filters") or []
    add(
        "filters",
        _norm_filters(got_filters) == _norm_filters(exp_filters),
        f"期望筛选 {json.dumps(exp_filters, ensure_ascii=False)}，实际 {json.dumps(got_filters, ensure_ascii=False)}",
    )

    exp_tr = case.get("expected_time_range")
    got_tr = plan.get("time_range")
    try:
        exp_bounds = resolve_time_range(exp_tr, today=today) if exp_tr is not None else None
        got_bounds = resolve_time_range(got_tr, today=today) if got_tr is not None else None
        tr_ok = exp_bounds == got_bounds
        tr_msg = (
            f"期望时间范围 {json.dumps(exp_tr, ensure_ascii=False)}（{exp_bounds}），"
            f"实际 {json.dumps(got_tr, ensure_ascii=False)}（{got_bounds}）"
        )
    except ValueError as exc:
        tr_ok = False
        tr_msg = f"时间范围无法解析：{exc}"
    add("time_range", tr_ok, tr_msg)

    add(
        "granularity",
        plan.get("granularity") == case.get("expected_granularity"),
        f"期望粒度 {case.get('expected_granularity')}，实际 {plan.get('granularity')}",
    )
    add(
        "limit",
        plan.get("limit") == case.get("expected_limit"),
        f"期望 limit {case.get('expected_limit')}，实际 {plan.get('limit')}",
    )
    if case.get("expected_sort"):
        exp_dir = str(case.get("expected_sort")).replace("value_", "")
        got_dir = (plan.get("sort") or {}).get("direction") if isinstance(plan.get("sort"), dict) else None
        add("sort", got_dir == exp_dir, f"期望排序方向 {exp_dir}，实际 {got_dir}")

    exp_ans = case.get("expected_answer")
    table = answer.get("table")
    if exp_ans is None:
        validation = answer.get("validation") or {}
        has_creds = (
            isinstance(table, dict)
            and isinstance(table.get("rows"), list)
            and isinstance(validation, dict)
            and validation.get("ok") is True
            and bool(answer.get("metric_cards"))
            and bool(answer.get("generated_sql"))
        )
        add(
            "result",
            has_creds,
            "问数答案缺少凭据（table/validation.ok/metric_cards/generated_sql）或校验未通过",
            "未回填期望答案，已校验返回结果与凭据齐备",
        )
    else:
        if not isinstance(table, dict):
            add("result", False, "问数答案缺少 table 结果")
        else:
            ok, msg = _compare_expected_answer(exp_ans, table)
            add("result", ok, msg, msg)
    return _finalize(result, checks)


def _judge_clarify(case: dict[str, Any], answer: dict[str, Any], result: dict[str, Any]) -> dict[str, Any]:
    plan = answer.get("plan_used") or {}
    clar = answer.get("clarification") if isinstance(answer.get("clarification"), dict) else {}
    checks: list[dict[str, Any]] = []

    def add(name: str, ok: bool, fail_msg: str) -> None:
        checks.append({"name": name, "ok": bool(ok), "message": "" if ok else fail_msg})

    ans_type = answer.get("answer_type")
    intent = answer.get("intent")
    add(
        "behavior",
        ans_type == "clarification" and intent in ("ask_metric", "other"),
        f"期望澄清反问（clarification/ask_metric|other），实际 {ans_type}/{intent}",
    )
    amb = plan.get("ambiguity") if isinstance(plan, dict) else None
    add(
        "ambiguity",
        isinstance(amb, dict) and amb.get("detected") is True,
        f"期望 plan_used.ambiguity.detected=true，实际 {amb}",
    )
    question = clar.get("question")
    add(
        "clarification_question",
        isinstance(question, str) and bool(question.strip()),
        "clarification.question 为空",
    )
    expected_candidates = set(case.get("expected_candidates") or [])
    got_ids = {
        c.get("metric_id")
        for c in (clar.get("candidates") or [])
        if isinstance(c, dict) and c.get("metric_id")
    }
    add(
        "candidates",
        expected_candidates.issubset(got_ids),
        f"期望候选包含 {sorted(expected_candidates)}，实际 {sorted(got_ids)}",
    )
    return _finalize(result, checks)


def _judge_explain(case: dict[str, Any], answer: dict[str, Any], result: dict[str, Any]) -> dict[str, Any]:
    glossary = _glossary_by_term()
    explanation = answer.get("explanation") if isinstance(answer.get("explanation"), dict) else {}
    checks: list[dict[str, Any]] = []

    def add(name: str, ok: bool, fail_msg: str) -> None:
        checks.append({"name": name, "ok": bool(ok), "message": "" if ok else fail_msg})

    ans_type = answer.get("answer_type")
    intent = answer.get("intent")
    add(
        "behavior",
        ans_type == "answer" and intent == "explain_concept",
        f"期望概念解释（answer/explain_concept），实际 {ans_type}/{intent}",
    )
    add(
        "no_sql",
        answer.get("table") is None and answer.get("generated_sql") is None,
        "概念解释不应包含 table 或 generated_sql",
    )

    terms_list = [t for t in (explanation.get("terms") or []) if isinstance(t, dict)]
    citations = [c for c in (explanation.get("citations") or []) if isinstance(c, dict)]
    covered = {t.get("term") for t in terms_list if t.get("term")} | {
        c.get("ref") for c in citations if c.get("source") == "glossary" and c.get("ref")
    }
    expected_terms = [t for t in (case.get("expected_terms") or []) if isinstance(t, str)]
    missing_terms = [t for t in expected_terms if t not in covered]
    add(
        "terms",
        not missing_terms,
        f"未覆盖期望术语：{'、'.join(missing_terms)}（已覆盖：{'、'.join(sorted(str(x) for x in covered)) or '无'}）",
    )

    summary = answer.get("summary")
    summary_fail = ""
    if not isinstance(summary, str) or not summary.strip():
        summary_fail = "summary 为空"
    else:
        term_defs = {t.get("term"): t.get("definition") for t in terms_list if t.get("term")}
        to_check: list[str] = list(expected_terms)
        for t in terms_list:
            term = t.get("term")
            if isinstance(term, str) and term and term not in to_check:
                to_check.append(term)
        for term in to_check:
            if term not in summary:
                summary_fail = f"summary 未包含术语「{term}」"
                break
            defn = term_defs.get(term) or (glossary.get(term) or {}).get("definition") or ""
            if not _definition_key_points_ok(defn, summary):
                summary_fail = f"summary 缺少术语「{term}」的关键定义要点"
                break
    add("summary", not summary_fail, summary_fail)

    cited_ids = {str(x) for x in (explanation.get("cited_metric_ids") or []) if x}
    card_ids = {
        c.get("id") for c in (answer.get("metric_cards") or []) if isinstance(c, dict) and c.get("id")
    }
    all_cited = cited_ids | {str(x) for x in card_ids}
    traceable = {c.get("ref") for c in citations if c.get("source") == "metric" and c.get("ref")} | card_ids
    related_checks: list[tuple[str, list[str]]] = []
    for term in expected_terms:
        rel = (glossary.get(term) or {}).get("related_metric_ids") or []
        if rel:
            related_checks.append((term, [str(x) for x in rel]))
    for t in terms_list:
        term = t.get("term")
        rel = t.get("related_metric_ids") or []
        if term and rel and all(term != name for name, _ in related_checks):
            related_checks.append((term, [str(x) for x in rel]))
    ref_fail = ""
    for term, rel in related_checks:
        rel_set = set(rel)
        used = all_cited & rel_set
        if not used:
            ref_fail = f"未引用术语「{term}」的相关口径（应至少引用 1 个：{'/'.join(rel)}）"
            break
        if not (used & traceable):
            ref_fail = f"术语「{term}」引用的口径不可追溯（未出现在 citations/metric_cards）"
            break
    add("references", not ref_fail, ref_fail)
    return _finalize(result, checks)


def judge_case(case: dict[str, Any], answer: dict[str, Any], today=None) -> dict[str, Any]:
    """按 §10.2 判定单条用例的语义层结果（供测试与引擎复用）。"""
    today = today or get_as_of_date()
    behavior = case.get("expected_behavior")
    start_latency = answer.get("latency_ms")
    latency_ms = int(start_latency) if isinstance(start_latency, (int, float)) else 0
    result = _base_result(case, answer, latency_ms)
    if behavior == "ask":
        return _judge_ask(case, answer, result, today)
    if behavior == "clarify":
        return _judge_clarify(case, answer, result)
    if behavior == "explain":
        return _judge_explain(case, answer, result)
    checks = [
        {
            "name": "behavior",
            "ok": False,
            "message": f"不支持的 expected_behavior：{behavior!r}（仅支持 ask/explain/clarify）",
        }
    ]
    return _finalize(result, checks)


def _run_semantic_case(case: dict[str, Any], mode: str, today) -> dict[str, Any]:
    start = time.perf_counter()
    answer: dict[str, Any] | None = None
    error: str | None = None
    try:
        answer = nlq_service.ask_question(str(case.get("question") or ""), mode)
    except ApiError as exc:
        error = f"{exc.code}：{exc.message}" if getattr(exc, "code", None) else exc.message
    except Exception as exc:  # noqa: BLE001
        error = f"执行异常：{exc}"
    elapsed = int((time.perf_counter() - start) * 1000)
    if answer is None:
        result = _base_result(case, None, elapsed)
        checks = [{"name": "behavior", "ok": False, "message": error or "问数执行失败"}]
        return _finalize(result, checks)
    return judge_case(case, answer, today=today)


# ---------------------------------------------------------------------------
# 裸 LLM 基线：模型直接写 SQL 并执行
# ---------------------------------------------------------------------------
_BASELINE_SQL_RE = re.compile(r"(?is)\b(SELECT|WITH)\b")


def _extract_sql(text: Any) -> str:
    if not isinstance(text, str):
        return ""
    s = text.strip()
    if not s:
        return ""
    blocks = re.findall(r"```[a-zA-Z0-9_-]*\s*(.*?)```", s, flags=re.S)
    for b in blocks:
        if _BASELINE_SQL_RE.search(b):
            s = b.strip()
            break
    m = _BASELINE_SQL_RE.search(s)
    if not m:
        # 非 SELECT/WITH 输出原样交给只读护栏拦截（如 DROP TABLE ...）
        return s
    return s[m.start():].strip()


def _schema_summary() -> str:
    """库表结构摘要（表名 + 列名/类型），不含任何口径定义。"""
    try:
        con = storage.get_demo_conn(read_only=True)
    except FileNotFoundError:
        return "（演示库不可用）"
    try:
        rows = con.execute(
            "SELECT table_name, column_name, data_type FROM information_schema.columns "
            "WHERE table_schema = 'main' ORDER BY table_name, ordinal_position"
        ).fetchall()
    except Exception:  # noqa: BLE001
        rows = []
    finally:
        try:
            con.close()
        except Exception:  # noqa: BLE001
            pass
    tables: dict[str, list[str]] = {}
    for t, c, dt in rows:
        if t == "demo_meta":
            continue
        tables.setdefault(str(t), []).append(f"{c} {dt}")
    if not tables:
        return "（库表结构不可用）"
    lines = []
    for t, cols in tables.items():
        lines.append(f"- {t}({', '.join(cols)})")
    return "\n".join(lines)


def _compare_baseline_result(
    expected_answer: Any,
    columns: list[str],
    rows: list[list[Any]],
) -> tuple[bool, str]:
    if expected_answer is None:
        return False, "用例未回填 expected_answer，无法核对基线结果"
    _, exp_rows, err = _expected_rows(expected_answer)
    if err:
        return False, f"期望答案格式非法：{err}"
    if not columns:
        return False, "基线 SQL 未返回列"
    exp_values = [r.get("value") for r in exp_rows]
    act_values = [row[-1] if row else None for row in rows]
    if len(act_values) != len(exp_values):
        return False, f"结果行数不一致（期望 {len(exp_values)} 行，实际 {len(act_values)} 行）"

    def _vkey(v: Any) -> tuple[int, float, str]:
        if v is None:
            return (2, 0.0, "")
        if isinstance(v, bool):
            return (1, 0.0, "true" if v else "false")
        if _is_number(v):
            return (0, float(v), "")
        return (1, 0.0, str(v))

    exp_sorted = sorted(exp_values, key=_vkey)
    act_sorted = sorted(act_values, key=_vkey)
    for ev, av in zip(exp_sorted, act_sorted):
        if not _value_tolerance_equal(av, ev):
            return (
                False,
                f"指标值不一致：期望 {[ _fmt_num(v) for v in exp_sorted ]}，"
                f"实际 {[ _fmt_num(v) for v in act_sorted ]}",
            )
    return True, f"结果与参考值一致（{len(exp_rows)} 行）"


def _baseline_case_result(
    case: dict[str, Any],
    *,
    passed: bool,
    checks: list[dict[str, Any]],
    actual_behavior: str,
    row_count: int | None,
    sql: str | None,
    latency_ms: int,
) -> dict[str, Any]:
    failed = [c for c in checks if not c["ok"]]
    return {
        "case_id": case.get("id"),
        "question": case.get("question"),
        "expected_behavior": case.get("expected_behavior"),
        "actual_behavior": actual_behavior,
        "expected_metric_id": case.get("expected_metric_id"),
        "actual_metric_id": None,
        "passed": bool(passed),
        "checks": checks,
        "failure_reason": None if not failed else (failed[0].get("message") or failed[0].get("name")),
        "qa_id": None,
        "actual_answer": {
            "answer_type": "answer" if actual_behavior == "ask" else None,
            "metric_id": None,
            "row_count": row_count,
        },
        "latency_ms": latency_ms,
        "generated_sql": sql,
    }


def _run_baseline_case(case: dict[str, Any], provider: Any, schema_summary: str) -> tuple[dict[str, Any], bool]:
    """返回 (EvaluationResult, llm_call_failed)。"""
    start = time.perf_counter()
    if case.get("expected_behavior") != "ask":
        msg = (
            "裸 LLM SQL 基线不适用：非问数用例"
            "（clarify/explain 需要歧义反问或概念解释，基线仅能直接写 SQL）"
        )
        checks = [
            {"name": "behavior", "ok": False, "message": msg},
            {"name": "result", "ok": False, "message": "未生成可比较 SQL"},
        ]
        res = _baseline_case_result(
            case,
            passed=False,
            checks=checks,
            actual_behavior="error",
            row_count=None,
            sql=None,
            latency_ms=int((time.perf_counter() - start) * 1000),
        )
        return res, False

    user_prompt = f"库表结构摘要：\n{schema_summary}\n\n问题：{case.get('question')}"
    try:
        raw_text = provider.chat_text(_BASELINE_SYSTEM_PROMPT, user_prompt, temperature=0.0)
    except Exception as exc:  # noqa: BLE001
        msg = f"LLM 调用失败：{getattr(exc, 'message', None) or str(exc) or exc.__class__.__name__}"
        checks = [
            {"name": "sql", "ok": False, "message": msg},
            {"name": "result", "ok": False, "message": "未生成可执行 SQL"},
        ]
        res = _baseline_case_result(
            case,
            passed=False,
            checks=checks,
            actual_behavior="error",
            row_count=None,
            sql=None,
            latency_ms=int((time.perf_counter() - start) * 1000),
        )
        return res, True

    sql = _extract_sql(raw_text)
    if not sql:
        msg = "模型未输出可识别的 SQL 语句"
        checks = [
            {"name": "sql", "ok": False, "message": msg},
            {"name": "result", "ok": False, "message": "未生成可执行 SQL"},
        ]
        res = _baseline_case_result(
            case,
            passed=False,
            checks=checks,
            actual_behavior="error",
            row_count=None,
            sql=None,
            latency_ms=int((time.perf_counter() - start) * 1000),
        )
        return res, False

    try:
        validate_read_only_sql(sql)
    except ApiError as exc:
        checks = [
            {"name": "sql", "ok": False, "message": f"只读 SQL 护栏拦截：{exc.message}"},
            {"name": "result", "ok": False, "message": "SQL 未执行"},
        ]
        res = _baseline_case_result(
            case,
            passed=False,
            checks=checks,
            actual_behavior="error",
            row_count=None,
            sql=sql,
            latency_ms=int((time.perf_counter() - start) * 1000),
        )
        return res, False

    try:
        exec_res = execute_readonly_sql(sql, max_fetch_rows=BASELINE_MAX_ROWS)
    except ApiError as exc:
        checks = [
            {"name": "sql", "ok": True, "message": ""},
            {"name": "result", "ok": False, "message": f"SQL 执行失败：{exc.message}"},
        ]
        res = _baseline_case_result(
            case,
            passed=False,
            checks=checks,
            actual_behavior="error",
            row_count=None,
            sql=sql,
            latency_ms=int((time.perf_counter() - start) * 1000),
        )
        return res, False

    ok, msg = _compare_baseline_result(
        case.get("expected_answer"), exec_res["columns"], exec_res["rows"]
    )
    checks = [
        {"name": "sql", "ok": True, "message": ""},
        {"name": "result", "ok": ok, "message": "" if ok else msg},
    ]
    if ok:
        # 与语义层 result 检查保持一致的通过提示
        checks[1]["message"] = msg
    res = _baseline_case_result(
        case,
        passed=ok,
        checks=checks,
        actual_behavior="ask",
        row_count=exec_res["row_count"],
        sql=sql,
        latency_ms=int((time.perf_counter() - start) * 1000),
    )
    return res, False


def _run_baseline(cases: list[dict[str, Any]], provider: Any, llm_settings: dict[str, Any]) -> dict[str, Any]:
    schema_summary = _schema_summary()
    results: list[dict[str, Any]] = []
    for case in cases:
        res, llm_failed = _run_baseline_case(case, provider, schema_summary)
        if llm_failed:
            return {
                "status": "failed",
                "note": f"裸 LLM 基线调用失败：{res.get('failure_reason') or 'LLM 调用失败'}",
                "total": None,
                "passed": None,
                "accuracy": None,
                "results": None,
            }
        results.append(res)
    total = len(cases)
    passed = sum(1 for r in results if r["passed"])
    accuracy = round(passed / total, 4) if total else 0.0
    provider_name = getattr(provider, "name", None) or str(llm_settings.get("provider") or "llm")
    provider_model = getattr(provider, "model", None) or str(llm_settings.get("model") or "")
    model_label = f"{provider_name}:{provider_model}" if provider_model else str(provider_name)
    return {
        "status": "completed",
        "note": (
            f"裸 LLM 直接写 SQL 基线（{model_label}）；提示词仅含库表结构与问题，不提供口径定义，"
            "SQL 经只读护栏执行后与期望结果对比；非问数用例不适用"
        ),
        "total": total,
        "passed": passed,
        "accuracy": accuracy,
        "results": results,
    }


# ---------------------------------------------------------------------------
# 用例选择 / 运行持久化 / 查询
# ---------------------------------------------------------------------------
def _llm_config() -> dict[str, Any]:
    try:
        con = storage.get_meta_conn()
        try:
            return storage.get_llm_settings(con)
        finally:
            con.close()
    except Exception:  # noqa: BLE001
        return {}


def _select_cases(
    case_ids: list[str] | None,
    include_seed: bool,
    include_feedback: bool,
) -> list[dict[str, Any]]:
    fb_service.ensure_ready()
    con = storage.get_meta_conn()
    try:
        fb_service.ensure_schema(con)
        fb_service.sync_seed_cases(con)
        con.commit()
        if case_ids:
            placeholders = ",".join("?" for _ in case_ids)
            rows = con.execute(
                f"SELECT * FROM eval_cases WHERE active = 1 AND id IN ({placeholders}) ORDER BY id ASC",
                list(dict.fromkeys(case_ids)),
            ).fetchall()
        else:
            sources: list[str] = []
            if include_seed:
                sources.append("seed")
            if include_feedback:
                sources.append("feedback")
            if not sources:
                rows = []
            else:
                placeholders = ",".join("?" for _ in sources)
                rows = con.execute(
                    f"SELECT * FROM eval_cases WHERE active = 1 AND source IN ({placeholders}) ORDER BY id ASC",
                    sources,
                ).fetchall()
    finally:
        con.close()
    return [fb_service._eval_case_from_row(r) for r in rows]


def _by_behavior(case_results: list[dict[str, Any]]) -> dict[str, dict[str, int]]:
    out: dict[str, dict[str, int]] = {
        "ask": {"total": 0, "passed": 0},
        "clarify": {"total": 0, "passed": 0},
        "explain": {"total": 0, "passed": 0},
    }
    for r in case_results:
        b = r.get("expected_behavior")
        if b not in out:
            out[b] = {"total": 0, "passed": 0}
        out[b]["total"] += 1
        if r.get("passed"):
            out[b]["passed"] += 1
    return out


def run_evaluation(payload: dict[str, Any] | None = None) -> dict[str, Any]:
    """执行一次评测并持久化 eval_runs，返回完整 EvalRun（CONTRACT §5.7.3）。"""
    if payload is None:
        payload = {}
    if not isinstance(payload, dict):
        raise ApiError("VALIDATION_ERROR", "评测请求体必须是 JSON 对象", 422)

    mode_raw = payload.get("mode", "rule")
    if mode_raw is None:
        mode_raw = "rule"
    if not isinstance(mode_raw, str) or mode_raw not in EVAL_MODES:
        raise ApiError(
            "INVALID_EVAL_MODE",
            f"评测模式非法：{mode_raw!r}（仅支持 {'/'.join(EVAL_MODES)}）",
            400,
        )
    mode = mode_raw

    baseline_flag = payload.get("baseline", False)
    if baseline_flag is None:
        baseline_flag = False
    if not isinstance(baseline_flag, bool):
        raise ApiError("VALIDATION_ERROR", "baseline 必须是布尔值", 422)

    case_ids_raw = payload.get("case_ids")
    case_ids: list[str] | None = None
    if case_ids_raw is not None:
        if not isinstance(case_ids_raw, list) or not all(
            isinstance(x, str) and x.strip() for x in case_ids_raw
        ):
            raise ApiError("VALIDATION_ERROR", "case_ids 必须是字符串数组或 null", 422)
        case_ids = [x.strip() for x in case_ids_raw] or None

    include_seed = payload.get("include_seed", True)
    include_feedback = payload.get("include_feedback", True)
    for name, flag in (("include_seed", include_seed), ("include_feedback", include_feedback)):
        if not isinstance(flag, bool):
            raise ApiError("VALIDATION_ERROR", f"{name} 必须是布尔值", 422)

    llm_settings = _llm_config()
    provider = get_provider() if mode in ("auto", "llm") else None
    if mode == "llm" and provider is None:
        raise ApiError(
            "INVALID_EVAL_MODE",
            "评测模式 llm 需要先配置 LLM（当前 provider=none 或未配置完成），请改用 rule/auto 模式或先在设置页配置模型",
            400,
        )
    if mode == "rule":
        model: str | None = None
    else:
        p = provider or get_provider()
        if p is not None:
            p_name = getattr(p, "name", None) or str(llm_settings.get("provider") or "llm")
            p_model = getattr(p, "model", None) or str(llm_settings.get("model") or "")
            model = f"{p_name}:{p_model}" if p_model else str(p_name)
        else:
            model = None

    cases = _select_cases(case_ids, include_seed, include_feedback)
    today = get_as_of_date()
    case_results = [_run_semantic_case(case, mode, today) for case in cases]

    total = len(cases)
    passed = sum(1 for r in case_results if r["passed"])
    accuracy = round(passed / total, 4) if total else 0.0
    by_behavior = _by_behavior(case_results)

    baseline_status = "skipped"
    baseline_total: int | None = None
    baseline_passed: int | None = None
    baseline_accuracy: float | None = None
    baseline_note: str | None = None
    baseline_results: list[dict[str, Any]] | None = None
    if not baseline_flag:
        baseline_note = "本次未请求基线对比"
    else:
        base_provider = get_provider()
        if base_provider is None:
            baseline_note = "未配置 LLM（provider=none），裸 LLM 基线跳过"
        else:
            out = _run_baseline(cases, base_provider, llm_settings)
            baseline_status = out["status"]
            baseline_note = out["note"]
            if baseline_status == "completed":
                baseline_total = out["total"]
                baseline_passed = out["passed"]
                baseline_accuracy = out["accuracy"]
                baseline_results = out["results"]

    created_at = storage.now_iso()
    fb_service.ensure_ready()
    con = storage.get_meta_conn()
    try:
        fb_service.ensure_schema(con)
        cur = con.execute(
            "INSERT INTO eval_runs (mode, model, total_cases, passed_cases, accuracy, baseline_status, "
            "baseline_total, baseline_passed, baseline_accuracy, case_results_json, created_at, "
            "baseline_note, baseline_results_json) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (
                mode,
                model,
                total,
                passed,
                accuracy,
                baseline_status,
                baseline_total,
                baseline_passed,
                baseline_accuracy,
                json.dumps(case_results, ensure_ascii=False),
                created_at,
                baseline_note,
                json.dumps(baseline_results, ensure_ascii=False)
                if baseline_results is not None
                else None,
            ),
        )
        run_id = int(cur.lastrowid)
        con.commit()
    except Exception:
        con.rollback()
        raise
    finally:
        con.close()

    return {
        "id": run_id,
        "mode": mode,
        "model": model,
        "total_cases": total,
        "passed_cases": passed,
        "accuracy": accuracy,
        "baseline_status": baseline_status,
        "baseline_total": baseline_total,
        "baseline_passed": baseline_passed,
        "baseline_accuracy": baseline_accuracy,
        "baseline_note": baseline_note,
        "baseline_results": baseline_results,
        "by_behavior": by_behavior,
        "case_results": case_results,
        "created_at": created_at,
    }


def _run_from_row(row: Any) -> dict[str, Any]:
    case_results = fb_service._loads(row["case_results_json"], [])
    if not isinstance(case_results, list):
        case_results = []
    baseline_results = None
    if "baseline_results_json" in row.keys():
        baseline_results = fb_service._loads(row["baseline_results_json"], None)
    baseline_note = row["baseline_note"] if "baseline_note" in row.keys() else None
    return {
        "id": row["id"],
        "mode": row["mode"],
        "model": row["model"],
        "total_cases": row["total_cases"],
        "passed_cases": row["passed_cases"],
        "accuracy": row["accuracy"],
        "baseline_status": row["baseline_status"],
        "baseline_total": row["baseline_total"],
        "baseline_passed": row["baseline_passed"],
        "baseline_accuracy": row["baseline_accuracy"],
        "baseline_note": baseline_note,
        "baseline_results": baseline_results,
        "by_behavior": _by_behavior(case_results),
        "case_results": case_results,
        "created_at": row["created_at"],
    }


def list_eval_runs(limit: int = 20, offset: int = 0) -> dict[str, Any]:
    limit_val = max(1, min(100, int(limit)))
    offset_val = max(0, int(offset))
    fb_service.ensure_ready()
    con = storage.get_meta_conn()
    try:
        fb_service.ensure_schema(con)
        total = int(con.execute("SELECT COUNT(*) FROM eval_runs").fetchone()[0])
        rows = con.execute(
            "SELECT * FROM eval_runs ORDER BY id DESC LIMIT ? OFFSET ?",
            [limit_val, offset_val],
        ).fetchall()
    finally:
        con.close()
    items = [
        {
            "id": r["id"],
            "mode": r["mode"],
            "model": r["model"],
            "total_cases": r["total_cases"],
            "passed_cases": r["passed_cases"],
            "accuracy": r["accuracy"],
            "baseline_status": r["baseline_status"],
            "baseline_accuracy": r["baseline_accuracy"],
            "baseline_note": r["baseline_note"] if "baseline_note" in r.keys() else None,
            "created_at": r["created_at"],
        }
        for r in rows
    ]
    return {"items": items, "total": total}


def get_eval_run(run_id: int) -> dict[str, Any]:
    fb_service.ensure_ready()
    con = storage.get_meta_conn()
    try:
        fb_service.ensure_schema(con)
        row = con.execute("SELECT * FROM eval_runs WHERE id = ?", [int(run_id)]).fetchone()
    finally:
        con.close()
    if row is None:
        raise ApiError("EVAL_RUN_NOT_FOUND", f"评测运行不存在：{run_id}", 404)
    return _run_from_row(row)


__all__ = [
    "run_evaluation",
    "list_eval_runs",
    "get_eval_run",
    "judge_case",
]
