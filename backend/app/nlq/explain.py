"""概念解释答案组装（CONTRACT §5.3 Explanation / §7.6）。

只基于 seed_metrics.json 的 glossary + active 口径卡片/定义，不执行 SQL、不产出数字结果。
"""
from __future__ import annotations

from datetime import date
from typing import Any

from .textutil import normalize_text

_COMPARE_TERMS = (
    "区别",
    "不同",
    "是不是",
    "一回事",
    "算不算",
    "相比",
    "关系",
)


def _contrast_sentence(term_names: list[str]) -> str:
    names = set(term_names)

    if {"办件质效", "部门绩效考核"} <= names:
        return (
            "两者的区别在于：办件质效衡量办件办理结果（按期办结率、平均办结时长、超期率、"
            "满意度平均分等），部门绩效考核是包含办件质效、工作量、改革创新、作风纪律等"
            "多维度的综合考核体系；办件质效只是部门绩效考核的组成部分之一，二者不能等同。"
        )
    if ("受理量" in names or "办件量" in names) and "办结量" in names:
        return (
            "两者的核心区别是时间口径与过滤条件：受理量（办件量）按受理时间 accept_time 归属"
            "统计并排除已撤销办件；办结量按办结时间 finish_time 归属统计且仅统计已办结办件，"
            "跨月办件会落入办结月份。"
        )
    if {"按期办结率", "超期率"} <= names:
        return (
            "两者的分母相同（均为已办结办件、按办结时间 finish_time 归属），分子分别是 "
            "is_overdue='否' 与 is_overdue='是'；二者互为补数、之和约等于 100%，"
            "不要将超期率与超期办件数（绝对件数）混淆。"
        )
    if {"法定时限", "承诺时限"} <= names:
        return (
            "两者的区别：法定时限（dim_item.legal_days）是法律法规规定的最长办结时限底线；"
            "承诺时限（promised_days）是部门对外承诺的办结时限、通常不高于法定时限，"
            "并作为是否超期（is_overdue='是'）的判定依据。"
        )
    if "12345 热线工单" in names and ({"办件量", "受理量", "办结量"} & names):
        return (
            "两者不是同一类业务：12345 政务服务便民热线工单是群众提出的咨询、投诉、建议等"
            "诉求工单，不计入办件量、办结量等口径，演示库也不包含热线工单数据。"
        )
    if {"超期办件", "承诺时限"} <= names:
        return (
            "超期办件以承诺时限为判定基准：已办结且实际办结天数超过承诺时限"
            "（is_overdue='是'）的办件才算超期，未办结的「办理中」办件不进入超期统计。"
        )
    if {"办结时长", "承诺时限"} <= names:
        return (
            "办结时长（actual_days）是办件从受理到办结实际经历的天数，仅已办结办件有值；"
            "与承诺时限比较得到是否超期（is_overdue），平均办结时长是已办结办件 actual_days "
            "的均值（口径 m_avg_duration）。"
        )
    if len(term_names) >= 2:
        return "请结合上述定义区分这些概念，它们不是同一概念或同一口径。"
    return ""


def build_explanation(
    question: str,
    terms: list[dict[str, Any]],
    active_metrics_by_id: dict[str, dict[str, Any]],
    today: date | None = None,
) -> dict[str, Any]:
    """组装 concept explanation 答案片段：
    返回 {"summary": str, "explanation": Explanation, "metric_cards": [Metric...]}。
    """
    qn = normalize_text(question)
    term_names = [str(t.get("term")) for t in terms if t.get("term")]

    # 引用口径（仅 active，按出现顺序去重）
    cited_ids: list[str] = []
    for t in terms:
        for mid in t.get("related_metric_ids") or []:
            if mid in active_metrics_by_id and mid not in cited_ids:
                cited_ids.append(mid)

    metric_cards = [active_metrics_by_id[mid] for mid in cited_ids]

    # citations：glossary 术语引用（glossary 来源）+ metric 口径引用
    citations: list[dict[str, str]] = []
    seen_cit: set[tuple[str, str]] = set()
    for t in terms:
        if t.get("source") == "glossary" and t.get("term"):
            key = ("glossary", str(t["term"]))
            if key not in seen_cit:
                seen_cit.add(key)
                citations.append({"source": "glossary", "ref": str(t["term"])})
    for mid in cited_ids:
        key = ("metric", mid)
        if key not in seen_cit:
            seen_cit.add(key)
            citations.append({"source": "metric", "ref": mid})

    explanation_terms = [
        {
            "term": t.get("term"),
            "definition": t.get("definition") or "",
            "related_metric_ids": list(t.get("related_metric_ids") or []),
            "compare_with": list(t.get("compare_with") or []),
        }
        for t in terms
    ]

    if not terms:
        text = "未能找到与问题相关的术语或口径，请确认术语名称（如办件质效、受理量、办结量、超期率等）或换个问法。"
        return {
            "summary": text,
            "explanation": {
                "terms": [],
                "cited_metric_ids": [],
                "text": text,
                "citations": [],
            },
            "metric_cards": [],
        }

    comparison = any(m in qn for m in _COMPARE_TERMS)
    lines: list[str] = []

    if "一回事" in qn or "是不是" in qn:
        lines.append("不是一回事。")
    elif "算不算" in qn:
        if any(
            ("不计入" in (t.get("definition") or "")) or ("不是同一类" in (t.get("definition") or ""))
            for t in terms
        ):
            lines.append("不算。")

    if comparison:
        if "算不算" in qn:
            lines.append("概念辨析如下：")
        elif len(terms) == 2:
            lines.append("两者的区别如下：")
        else:
            lines.append("相关概念对比如下：")

    for t in terms:
        lines.append(f"「{t.get('term')}」：{t.get('definition') or ''}")

    if len(terms) >= 2:
        contrast = _contrast_sentence(term_names)
        if contrast:
            lines.append(contrast)

    if cited_ids:
        names = "、".join(
            f"{active_metrics_by_id[mid].get('name')}（{mid}，v{active_metrics_by_id[mid].get('version', 1)}）"
            for mid in cited_ids
        )
        lines.append(f"相关口径：{names}。")

    text = "\n".join(lines)
    return {
        "summary": text,
        "explanation": {
            "terms": explanation_terms,
            "cited_metric_ids": cited_ids,
            "text": text,
            "citations": citations,
        },
        "metric_cards": metric_cards,
    }
