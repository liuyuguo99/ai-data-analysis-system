"""规则模式 QueryPlan 解析（无模型可用，CONTRACT §7.1/7.2/7.4）。

流程：概念问法识别 → 时间范围 → 口径关键词最长匹配 → 歧义反问 → 维度/筛选/
排序/粒度/limit → 产出待校验 QueryPlan。
"""
from __future__ import annotations

import re
from datetime import date, timedelta
from typing import Any

from . import terms as terms_mod
from .lexicon import DIM_NAMES, load_lexicon
from .textutil import cn_to_int, find_all, first_sentence, mask_spans, normalize_text
from .time_range import month_bounds, quarter_bounds

CN_NUM = r"(?:\d+|[零〇一二两三四五六七八九十百]+)"
_QUARTER_CN = {"一": 1, "二": 2, "三": 3, "四": 4}


# ---------------------------------------------------------------------------
# 时间范围（中文）
# ---------------------------------------------------------------------------
def _mk_date(y: int, m: int, d: int) -> date | None:
    try:
        return date(int(y), int(m), int(d))
    except Exception:
        return None


def extract_time_range(qn: str, today: date) -> tuple[dict | None, list[tuple[int, int]]]:
    """从规范化问句（去空白小写）解析时间范围；返回 (time_range, 命中区间列表)。"""
    year_now = today.year

    # 1) 季度：YYYY年QN / 今年第X季度 / 今年QN / 第X季度
    quarter_patterns = [
        (r"((?:19|20)\d{2})年(?:第)?([1-4一二三四])季度", "year"),
        (r"(今年|去年|本年)(?:第)?([1-4一二三四])季度", "rel"),
        (r"((?:19|20)\d{2})年?q([1-4])", "year"),
        (r"(今年|去年|本年)q([1-4])", "rel"),
        (r"第?([1-4一二三四])季度", "bare"),
    ]
    for pat, mode in quarter_patterns:
        m = re.search(pat, qn)
        if not m:
            continue
        if mode == "year":
            y = int(m.group(1))
            q = int(m.group(2)) if m.group(2).isdigit() else _QUARTER_CN.get(m.group(2))
        elif mode == "rel":
            y = year_now - 1 if m.group(1) == "去年" else year_now
            q = int(m.group(2)) if m.group(2).isdigit() else _QUARTER_CN.get(m.group(2))
        else:
            y = year_now
            q = int(m.group(1)) if m.group(1).isdigit() else _QUARTER_CN.get(m.group(1))
        if q and 1 <= q <= 4:
            s, e = quarter_bounds(y, q)
            return {"type": "custom", "start": s.isoformat(), "end": e.isoformat()}, [m.span()]

    # 2) 显式日期范围 YYYY-MM-DD 到 YYYY-MM-DD
    m = re.search(r"(\d{4})-(\d{1,2})-(\d{1,2})(?:到|至|~|—)(\d{4})-(\d{1,2})-(\d{1,2})", qn)
    if m:
        s = _mk_date(m.group(1), m.group(2), m.group(3))
        e = _mk_date(m.group(4), m.group(5), m.group(6))
        if s and e and s <= e:
            return {"type": "custom", "start": s.isoformat(), "end": e.isoformat()}, [m.span()]

    # 3) 显式月份范围：YYYY年X月到Y月 / 今年X月到Y月 / X月到Y月
    month_range_patterns = [
        (r"((?:19|20)\d{2})年(\d{1,2})月(?:份)?(?:到|至|~|—|-)(\d{1,2})月(?:份)?", "year"),
        (r"(今年|本年|去年)(\d{1,2})月(?:份)?(?:到|至|~|—|-)(\d{1,2})月(?:份)?", "rel"),
        (r"(\d{1,2})月(?:份)?(?:到|至|~|—)(\d{1,2})月(?:份)?", "bare"),
    ]
    for pat, mode in month_range_patterns:
        m = re.search(pat, qn)
        if not m:
            continue
        try:
            if mode == "year":
                y = int(m.group(1))
                m1 = int(m.group(2))
                m2 = int(m.group(3))
            elif mode == "rel":
                y = year_now - 1 if m.group(1) == "去年" else year_now
                m1 = int(m.group(2))
                m2 = int(m.group(3))
            else:
                y = year_now
                m1 = int(m.group(1))
                m2 = int(m.group(2))
            if not (1 <= m1 <= 12 and 1 <= m2 <= 12):
                continue
            s, e = month_bounds(y, m1)
            if m2 < m1:
                y2 = y + 1
            else:
                y2 = y
            _s2, e = month_bounds(y2, m2)
            if s <= e:
                return {"type": "custom", "start": s.isoformat(), "end": e.isoformat()}, [m.span()]
        except Exception:
            continue

    # 4) 显式单月：YYYY年X月 / 今年X月
    single_month_patterns = [
        (r"((?:19|20)\d{2})年(\d{1,2})月(?:份)?", "year"),
        (r"(今年|本年)(\d{1,2})月(?:份)?", "rel"),
    ]
    for pat, mode in single_month_patterns:
        m = re.search(pat, qn)
        if not m:
            continue
        y = int(m.group(1)) if mode == "year" else year_now
        mo = int(m.group(2))
        if 1 <= mo <= 12:
            s, e = month_bounds(y, mo)
            return {"type": "custom", "start": s.isoformat(), "end": e.isoformat()}, [m.span()]

    # 5) 最近/近 N 个月
    m = re.search(rf"(?:最近|近)({CN_NUM})个月", qn)
    if m:
        n = cn_to_int(m.group(1))
        if n is None:
            n = 1
        n = max(1, min(24, n))
        return {"type": "last_n_months", "n": n}, [m.span()]

    # 6) 上个月 / 本月 / 今年 / 去年 / 今日
    simple_patterns = [
        (r"上个月|上月", {"type": "last_month"}),
        (r"本月至今|本月份|本月|这个月|当月", {"type": "this_month"}),
        (r"今年以来|年初至今|本年度|今年|本年", {"type": "this_year"}),
    ]
    for pat, spec in simple_patterns:
        m = re.search(pat, qn)
        if m:
            return dict(spec), [m.span()]

    m = re.search(r"去年", qn)
    if m:
        y = year_now - 1
        return {"type": "custom", "start": f"{y}-01-01", "end": f"{y}-12-31"}, [m.span()]

    m = re.search(r"今天|今日|当天", qn)
    if m:
        return {"type": "custom", "start": today.isoformat(), "end": today.isoformat()}, [m.span()]
    m = re.search(r"昨天", qn)
    if m:
        y = today - timedelta(days=1)
        return {"type": "custom", "start": y.isoformat(), "end": y.isoformat()}, [m.span()]

    return None, []


# ---------------------------------------------------------------------------
# 粒度 / 排序 / limit
# ---------------------------------------------------------------------------
def extract_granularity(text: str) -> str | None:
    if re.search(r"按季度|每季度|每个季度|分季度|逐季|季度趋势|按季", text):
        return "quarter"
    if re.search(r"按年|每年|每一年|年度趋势|逐年|分年度", text):
        return "year"
    if re.search(r"按天|按日|每日|每天|逐日", text):
        return "day"
    if re.search(r"按月|每个月|每月|逐月|月度|月趋势|趋势", text):
        return "month"
    return None


def _clamp_limit(n: int | None) -> int | None:
    if n is None:
        return None
    return max(1, min(1000, int(n)))


def extract_sort_limit(text: str) -> tuple[dict | None, int | None]:
    """从时间掩码后的规范化文本解析排序与 TopN。"""
    sort: dict | None = None
    limit: int | None = None

    m = re.search(rf"(?:最高|最多|最大|最好)的?({CN_NUM})(?:个|名|位|项)?", text)
    if m:
        return {"field": "value", "direction": "desc"}, _clamp_limit(cn_to_int(m.group(1)))
    m = re.search(rf"(?:最低|最少|最小|最差)的?({CN_NUM})(?:个|名|位|项)?", text)
    if m:
        return {"field": "value", "direction": "asc"}, _clamp_limit(cn_to_int(m.group(1)))
    m = re.search(rf"top({CN_NUM})", text)
    if m:
        return {"field": "value", "direction": "desc"}, _clamp_limit(cn_to_int(m.group(1)))
    m = re.search(rf"(?<!目)前({CN_NUM})(?:个|名|位|项)?", text)
    if m:
        return {"field": "value", "direction": "desc"}, _clamp_limit(cn_to_int(m.group(1)))
    m = re.search(rf"后({CN_NUM})(?:个|名|位|项)?", text)
    if m:
        return {"field": "value", "direction": "asc"}, _clamp_limit(cn_to_int(m.group(1)))
    if "排名" in text:
        sort = {"field": "value", "direction": "desc"}
    return sort, limit


# ---------------------------------------------------------------------------
# 口径关键词匹配
# ---------------------------------------------------------------------------
def match_metrics(
    text: str, active_metrics: list[dict[str, Any]]
) -> tuple[list[dict[str, Any]], list[tuple[int, int]]]:
    """按 name/aliases 最长关键词匹配；返回 (命中口径信息列表, 命中区间列表)。"""
    occurrences: list[tuple[int, int, int, int, str]] = []
    for m in active_metrics:
        kws: list[tuple[str, str]] = []
        if m.get("name"):
            kws.append((str(m["name"]), "name"))
        for alias in m.get("aliases") or []:
            kws.append((str(alias), "alias"))
        seen: set[str] = set()
        for kw, kind in kws:
            k = normalize_text(kw)
            if not k or k in seen:
                continue
            seen.add(k)
            for idx in find_all(text, k):
                # 关键词越长越优先；同长度时别名优先于名称（§7.1）
                occurrences.append((len(k), 0 if kind == "alias" else 1, idx, idx + len(k), m["id"]))

    occurrences.sort(key=lambda x: (-x[0], x[1], x[2]))
    metrics_by_id = {m["id"]: m for m in active_metrics}
    per_metric: dict[str, dict[str, Any]] = {}
    accepted_spans: list[tuple[int, int]] = []
    for length, _prio, start, end, mid in occurrences:
        if any(not (end <= a or start >= b) for a, b in accepted_spans):
            continue
        accepted_spans.append((start, end))
        info = per_metric.setdefault(
            mid,
            {"metric": metrics_by_id[mid], "max_len": 0, "first_pos": start, "spans": []},
        )
        info["max_len"] = max(info["max_len"], length)
        info["first_pos"] = min(info["first_pos"], start)
        info["spans"].append((start, end))
    ordered = sorted(per_metric.values(), key=lambda x: x["first_pos"])
    return ordered, accepted_spans


# ---------------------------------------------------------------------------
# 维度识别
# ---------------------------------------------------------------------------
_DIM_PREFIX = (
    r"(?:各|各个|每(?:个|一)?|按|分|不同|所有|全部|哪(?:个|些)?|"
    r"最高(?:的)?(?:" + CN_NUM + r")?(?:个|名|位|项)?|"
    r"最低(?:的)?(?:" + CN_NUM + r")?(?:个|名|位|项)?|"
    r"最(?:多|少|大|小)(?:的)?(?:" + CN_NUM + r")?(?:个|名|位|项)?|"
    r"(?<!目)前(?:" + CN_NUM + r")?(?:个|名|位|项)?|"
    r"后(?:" + CN_NUM + r")?(?:个|名|位|项)?|"
    r"排名(?:前|后)?(?:" + CN_NUM + r")?(?:个|名|位|项)?)"
)

_DIM_KEYWORDS: dict[str, str] = {
    "item_type": r"(?:事项类型|办件类型)",
    "eval_channel": r"(?:评价渠道)",
    "applicant_type": r"(?:申请人类型|申请人类别)",
    "item": r"(?:事项(?!类型))",
    "region": r"(?:区县|区|县)",
    "dept": r"(?:部门|科室)",
    "channel": r"(?:申请渠道|办理渠道|渠道)",
}
_DIM_ORDER = ["item_type", "eval_channel", "applicant_type", "item", "region", "dept", "channel"]


def detect_dimensions(
    text: str, metric: dict[str, Any]
) -> tuple[list[str], list[tuple[int, int]], list[str]]:
    """识别分组维度；只保留该口径支持的维度，不支持的丢弃并给 warning。"""
    metric_dims = [d for d in (metric.get("dimensions") or []) if isinstance(d, dict) and d.get("code")]
    dim_codes = {d["code"] for d in metric_dims}
    dim_order = {d["code"]: i for i, d in enumerate(metric_dims)}

    found: list[tuple[int, int, str]] = []
    for code in _DIM_ORDER:
        pat = re.compile(_DIM_PREFIX + _DIM_KEYWORDS[code])
        for m in pat.finditer(text):
            if m.end() > m.start():
                found.append((m.start(), m.end(), code))

    # 长匹配优先，避免「事项类型」被「事项」截断等
    found.sort(key=lambda x: (-(x[1] - x[0]), x[0]))
    spans: list[tuple[int, int]] = []
    codes_found: list[str] = []
    for start, end, code in found:
        if any(not (end <= a or start >= b) for a, b in spans):
            continue
        spans.append((start, end))
        if code not in codes_found:
            codes_found.append(code)

    warnings: list[str] = []
    supported: list[str] = []
    for code in codes_found:
        if code in dim_codes:
            supported.append(code)
        else:
            warnings.append(
                f"口径「{metric.get('name')}」不支持维度「{DIM_NAMES.get(code, code)}」，已忽略"
            )
    supported.sort(key=lambda c: dim_order.get(c, 999))
    # 返回全部已识别 span（含不支持的维度词），用于后续筛选掩码
    return supported, spans, warnings


# ---------------------------------------------------------------------------
# 筛选识别
# ---------------------------------------------------------------------------
def _choose_dim(norm_val: str, dims: list[str], text: str, start: int, end: int) -> str:
    if len(dims) == 1:
        return dims[0]
    ctx = text[max(0, start - 4): min(len(text), end + 4)]
    if "评价" in ctx or norm_val in ("短信", "窗口评价器"):
        if "eval_channel" in dims:
            return "eval_channel"
    if "channel" in dims:
        return "channel"
    return dims[0]


def extract_filters(
    masked_text: str, metric: dict[str, Any], lexicon: dict[str, Any]
) -> list[dict[str, Any]]:
    """识别维度值筛选（区县/部门/渠道/事项类型/事项/申请人类型/评价渠道）。"""
    metric_dims = [d for d in (metric.get("dimensions") or []) if isinstance(d, dict) and d.get("code")]
    dim_codes = {d["code"] for d in metric_dims}

    # norm_value -> [(display_value, dim_code)]
    value_map: dict[str, list[tuple[str, str]]] = {}

    def add(dim: str, display: str, code: str | None = None) -> None:
        if dim not in dim_codes:
            return
        nd = normalize_text(display)
        if nd and (display, dim) not in value_map.get(nd, []):
            value_map.setdefault(nd, []).append((display, dim))
        if code:
            nc = normalize_text(str(code))
            if nc and (str(code), dim) not in value_map.get(nc, []):
                value_map.setdefault(nc, []).append((str(code), dim))

    for name, code in lexicon.get("regions") or []:
        add("region", name, code)
    for name, code in lexicon.get("depts") or []:
        add("dept", name, code)
    for name, code in lexicon.get("items") or []:
        add("item", name, code)
    for v in lexicon.get("item_types") or []:
        add("item_type", v)
    for v in lexicon.get("channels") or []:
        add("channel", v)
    for v in lexicon.get("applicant_types") or []:
        add("applicant_type", v)
    for v in lexicon.get("eval_channels") or []:
        add("eval_channel", v)

    occurrences: list[tuple[int, int, int, str]] = []
    for norm_val in value_map:
        for idx in find_all(masked_text, norm_val):
            occurrences.append((len(norm_val), idx, idx + len(norm_val), norm_val))
    occurrences.sort(key=lambda x: (-x[0], x[1]))

    spans: list[tuple[int, int]] = []
    grouped: dict[str, list[tuple[str, bool]]] = {}
    for _length, start, end, norm_val in occurrences:
        if any(not (end <= a or start >= b) for a, b in spans):
            continue
        spans.append((start, end))
        options = value_map[norm_val]
        dims = [d for _disp, d in options]
        dim = _choose_dim(norm_val, dims, masked_text, start, end)
        display = next((disp for disp, d in options if d == dim), options[0][0])
        prefix = masked_text[max(0, start - 2): start]
        negative = ("除" in prefix) or ("不含" in prefix) or ("排除" in prefix)
        grouped.setdefault(dim, []).append((display, negative))

    filters: list[dict[str, Any]] = []
    for d in metric_dims:
        code = d["code"]
        vals = grouped.get(code)
        if not vals:
            continue
        unique_vals: list[str] = []
        for v, _neg in vals:
            if v not in unique_vals:
                unique_vals.append(v)
        any_neg = any(neg for _v, neg in vals)
        if len(unique_vals) == 1:
            filters.append({"field": code, "op": "ne" if any_neg else "eq", "value": unique_vals[0]})
        else:
            filters.append({"field": code, "op": "not_in" if any_neg else "in", "value": unique_vals})
    return filters


# ---------------------------------------------------------------------------
# 歧义/反问
# ---------------------------------------------------------------------------
def _build_candidate(metric: dict[str, Any]) -> dict[str, Any]:
    tf = metric.get("time_field") or ""
    col = tf.split(".")[-1] if tf else ""
    tf_cn_map = {"accept_time": "受理时间", "finish_time": "办结时间", "eval_time": "评价时间"}
    tf_cn = tf_cn_map.get(col, col or "业务时间")
    if tf:
        reason = f"按{tf_cn}（{tf}）统计{metric.get('name') or metric.get('id')}"
    else:
        reason = f"{metric.get('name') or metric.get('id')}口径"
    return {
        "metric_id": metric.get("id"),
        "name": metric.get("name") or metric.get("id"),
        "time_field": tf or None,
        "definition_summary": first_sentence(metric.get("definition") or "", 60),
        "reason": reason,
    }


def _make_clarification_result(
    intent: str,
    reason: str,
    question: str,
    metrics_hit: list[dict[str, Any]],
    warnings: list[str],
) -> dict[str, Any]:
    full_candidates = [_build_candidate(m) for m in metrics_hit]
    plan = {
        "intent": intent,
        "metric_id": None,
        "metric_name": None,
        "dimensions": [],
        "filters": [],
        "time_range": None,
        "granularity": None,
        "limit": None,
        "sort": None,
        "ambiguity": {
            "detected": True,
            "question": question,
            "candidates": [
                {"metric_id": c["metric_id"], "name": c["name"], "reason": c["reason"]}
                for c in full_candidates
            ],
            "reason": reason,
        },
        "parser": "rule",
    }
    return {
        "plan": plan,
        "explain_terms": [],
        "clarification": {"question": question, "reason": reason, "candidates": full_candidates},
        "warnings": warnings,
    }


def _make_explain_result(explain_terms: list[dict[str, Any]], warnings: list[str]) -> dict[str, Any]:
    plan = {
        "intent": "explain_concept",
        "metric_id": None,
        "metric_name": None,
        "dimensions": [],
        "filters": [],
        "time_range": None,
        "granularity": None,
        "limit": None,
        "sort": None,
        "ambiguity": {"detected": False, "question": None, "candidates": []},
        "parser": "rule",
    }
    return {"plan": plan, "explain_terms": explain_terms, "clarification": None, "warnings": warnings}


def _multi_question(metrics_hit: list[dict[str, Any]]) -> str:
    ids = {m.get("id") for m in metrics_hit}
    if ids == {"m_case_volume", "m_completed_volume"}:
        return "您是想看按受理时间统计的办件量（受理量），还是按办结时间统计的办结量？"
    if ids == {"m_overdue_count", "m_overdue_rate"}:
        return "您是想看超期办件数（绝对件数），还是超期率（占比）？"
    if ids == {"m_avg_satisfaction", "m_good_rate"}:
        return "您是想看满意度平均分（评分均值），还是满意率（评分≥4 占比）？"
    names = "、".join(str(m.get("name")) for m in metrics_hit)
    return f"您具体想看哪个口径：{names}？"


def _generic_ambiguity_candidates(
    qn: str, metrics_by_id: dict[str, dict[str, Any]]
) -> list[dict[str, Any]]:
    def pick(ids: list[str]) -> list[dict[str, Any]]:
        return [metrics_by_id[i] for i in ids if i in metrics_by_id]

    if "满意度" in qn:
        return pick(["m_avg_satisfaction", "m_good_rate"])
    if "超期" in qn:
        return pick(["m_overdue_count", "m_overdue_rate"])
    if re.search(r"(?:多少|几)件", qn) or re.search(r"(?:办|受理|处理)(?:理)?了?(?:多少|几)", qn):
        return pick(["m_case_volume", "m_completed_volume"])
    return []


# ---------------------------------------------------------------------------
# 主入口
# ---------------------------------------------------------------------------
def parse_rule_question(
    question: str,
    active_metrics: list[dict[str, Any]],
    glossary: list[dict[str, Any]],
    today: date,
) -> dict[str, Any]:
    """规则模式解析问句 → {plan, explain_terms, clarification, warnings}。"""
    warnings: list[str] = []
    qn = normalize_text(question)
    metrics_by_id = {m["id"]: m for m in active_metrics if m.get("id")}

    # 1) 概念解释问法优先（且命中术语/口径）
    if terms_mod.is_explain_question(qn):
        explain_terms = terms_mod.extract_explain_terms(question, glossary, active_metrics)
        if explain_terms:
            return _make_explain_result(explain_terms, warnings)

    # 2) 时间范围
    time_range, time_spans = extract_time_range(qn, today)
    text_time_masked = mask_spans(qn, time_spans)

    # 3) 口径关键词最长匹配
    metric_infos, metric_spans = match_metrics(text_time_masked, active_metrics)
    if len(metric_infos) >= 2:
        metrics_hit = [info["metric"] for info in metric_infos]
        return _make_clarification_result(
            "ask_metric", "multiple_metrics", _multi_question(metrics_hit), metrics_hit, warnings
        )

    metric: dict[str, Any] | None = metric_infos[0]["metric"] if metric_infos else None
    if metric is None:
        # 3.1) 泛化问法歧义（办了多少件 / 超期情况 / 满意度）
        ambiguous = _generic_ambiguity_candidates(qn, metrics_by_id)
        if ambiguous:
            return _make_clarification_result(
                "ask_metric",
                "multiple_metrics",
                _multi_question(ambiguous),
                ambiguous,
                warnings,
            )
        # 3.2) 术语表命中（复合概念取数 → concept_too_broad；否则概念解释）
        g_matched = terms_mod.match_glossary_only(question, glossary)
        if g_matched:
            if terms_mod.is_data_question(qn) or time_range is not None:
                term = g_matched[0]
                rel_ids = [mid for mid in (term.get("related_metric_ids") or []) if mid in metrics_by_id]
                if len(g_matched) == 1 and len(rel_ids) == 1:
                    metric = metrics_by_id[rel_ids[0]]
                    metric_spans = []
                elif rel_ids:
                    cand_metrics = [metrics_by_id[mid] for mid in rel_ids]
                    names = "、".join(str(m.get("name")) for m in cand_metrics)
                    q = (
                        f"「{term.get('term')}」是复合概念，不对应单一数字口径，"
                        f"请指明您想查看的具体口径：{names}？"
                    )
                    return _make_clarification_result(
                        "ask_metric", "concept_too_broad", q, cand_metrics, warnings
                    )
                else:
                    q = (
                        f"抱歉，演示库不包含「{term.get('term')}」相关数据，"
                        "请换个查询口径（如办件量、办结量、超期率等）。"
                    )
                    return _make_clarification_result("other", "unsupported", q, [], warnings)
            else:
                explain_terms = terms_mod.extract_explain_terms(question, glossary, active_metrics)
                if explain_terms:
                    return _make_explain_result(explain_terms, warnings)
        # 3.3) 无法理解
        q = (
            "抱歉，暂时无法理解该问题或演示库不包含相关数据，"
            "请补充想查询的口径（如办件量、办结量、超期率等）或换个说法。"
        )
        return _make_clarification_result("other", "unsupported", q, [], warnings)

    # 4) 单口径问数解析
    text_after_metric = mask_spans(text_time_masked, metric_spans) if metric_spans else text_time_masked
    dim_codes, dim_spans, dim_warnings = detect_dimensions(text_after_metric, metric)
    warnings.extend(dim_warnings)
    sort, limit = extract_sort_limit(text_time_masked)
    granularity = extract_granularity(text_after_metric)
    filter_text = mask_spans(text_after_metric, dim_spans) if dim_spans else text_after_metric
    lexicon = load_lexicon()
    filters = extract_filters(filter_text, metric, lexicon)

    plan = {
        "intent": "ask_metric",
        "metric_id": metric["id"],
        "metric_name": metric.get("name"),
        "dimensions": dim_codes,
        "filters": filters,
        "time_range": time_range,
        "granularity": granularity,
        "limit": limit,
        "sort": sort,
        "ambiguity": {"detected": False, "question": None, "candidates": []},
        "parser": "rule",
    }
    return {"plan": plan, "explain_terms": [], "clarification": None, "warnings": warnings}
