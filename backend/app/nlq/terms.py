"""术语/概念匹配：概念问法识别、glossary 与口径名称/别名最长匹配。"""
from __future__ import annotations

from typing import Any

from .textutil import find_all, normalize_text

# 概念解释问法标记（§7.1）
EXPLAIN_MARKERS = (
    "区别",
    "不同",
    "是什么",
    "什么是",
    "算不算",
    "包含哪些",
    "包含什么",
    "有哪些",
    "怎么算",
    "如何算",
    "是不是",
    "一回事",
    "吗",
    "含义",
    "意思",
    "定义",
    "解释",
    "怎么理解",
    "指的是",
    "关系",
    "相比",
)

# 取数/数据类问法信号（用于区分「解释概念」与「对复合概念取数」）
DATA_MARKERS = (
    "多少",
    "几",
    "怎么样",
    "如何",
    "情况",
    "趋势",
    "排名",
    "分布",
    "最高",
    "最低",
    "统计",
    "数量",
    "件数",
    "是哪些",
)


def is_explain_question(qn: str) -> bool:
    return any(m in qn for m in EXPLAIN_MARKERS)


def is_data_question(qn: str) -> bool:
    return any(m in qn for m in DATA_MARKERS)


def _scan_entries(
    qn: str,
    entries: list[tuple[int, str, Any]],
) -> list[tuple[int, int, Any]]:
    """entries: [(priority, normalized_keyword, payload)]；返回按出现顺序接受的 (start, end, payload)。"""
    occurrences: list[tuple[int, int, int, int, Any]] = []
    for priority, kw, payload in entries:
        if not kw:
            continue
        for idx in find_all(qn, kw):
            occurrences.append((priority, -len(kw), idx, idx + len(kw), payload))
    occurrences.sort(key=lambda x: (x[0], x[1], x[2]))
    accepted: list[tuple[int, int, Any]] = []
    spans: list[tuple[int, int]] = []
    for _prio, _neg_len, start, end, payload in occurrences:
        if any(not (end <= a or start >= b) for a, b in spans):
            continue
        spans.append((start, end))
        accepted.append((start, end, payload))
    accepted.sort(key=lambda x: x[0])
    return accepted


def match_glossary_only(question: str, glossary: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """仅按术语表（规范名优先于别名）匹配，返回命中的 glossary 项（按出现顺序去重）。"""
    qn = normalize_text(question)
    entries: list[tuple[int, str, Any]] = []
    for g in glossary:
        term = g.get("term")
        if not term:
            continue
        entries.append((1, normalize_text(term), g))
        for alias in g.get("aliases") or []:
            entries.append((3, normalize_text(alias), g))
    matched = _scan_entries(qn, entries)
    out: list[dict[str, Any]] = []
    seen: set[str] = set()
    for _s, _e, g in matched:
        key = str(g.get("term"))
        if key in seen:
            continue
        seen.add(key)
        out.append(g)
    return out


def _metric_term(metric: dict[str, Any]) -> dict[str, Any]:
    return {
        "term": metric.get("name") or metric.get("id"),
        "definition": metric.get("definition") or "",
        "related_metric_ids": [metric.get("id")],
        "compare_with": [],
        "source": "metric",
    }


def _glossary_term(g: dict[str, Any]) -> dict[str, Any]:
    return {
        "term": g.get("term"),
        "definition": g.get("definition") or "",
        "related_metric_ids": list(g.get("related_metric_ids") or []),
        "compare_with": list(g.get("compare_with") or []),
        "source": "glossary",
    }


def extract_explain_terms(
    question: str,
    glossary: list[dict[str, Any]],
    active_metrics: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """概念解释场景的术语抽取（§7.6）。

    优先级：glossary 规范名 > active 口径名 > glossary 别名 > 口径别名；
    单一术语时再从定义文本与 compare_with 补全相关术语（如「超期办件」→「承诺时限」）。
    """
    qn = normalize_text(question)
    entries: list[tuple[int, str, Any]] = []
    for g in glossary:
        term = g.get("term")
        if not term:
            continue
        entries.append((1, normalize_text(term), ("glossary", g)))
        for alias in g.get("aliases") or []:
            entries.append((3, normalize_text(alias), ("glossary", g)))
    for m in active_metrics:
        name = m.get("name")
        if name:
            entries.append((2, normalize_text(name), ("metric", m)))
        for alias in m.get("aliases") or []:
            entries.append((4, normalize_text(alias), ("metric", m)))

    matched = _scan_entries(qn, entries)
    terms: list[dict[str, Any]] = []
    seen: set[str] = set()
    for _s, _e, (kind, obj) in matched:
        info = _glossary_term(obj) if kind == "glossary" else _metric_term(obj)
        key = str(info.get("term"))
        if not key or key in seen:
            continue
        seen.add(key)
        terms.append(info)

    if len(terms) == 1 and glossary:
        primary = terms[0]
        def_norm = normalize_text(primary.get("definition") or "")
        compare_norm = {normalize_text(c) for c in (primary.get("compare_with") or [])}
        for g in glossary:
            gname = g.get("term")
            if not gname:
                continue
            gkey = normalize_text(gname)
            if gname in seen or not gkey:
                continue
            if gkey in def_norm or gkey in compare_norm:
                info = _glossary_term(g)
                seen.add(gname)
                terms.append(info)
    return terms
