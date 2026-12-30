"""LLM 解析路径（CONTRACT §7.1/§11）：只让模型输出 QueryPlan 语义字段，不写 SQL。

- 系统提示词来自 backend/app/llm/prompts/nlq_plan_system.txt；
- 仅发送用户问题、口径摘要、术语表摘要（不发全量数据/不发 SQL 公式）；
- 输出严格 JSON 校验：拒绝 SQL、拒绝未知字段；之后交给 validator 做业务校验。
"""
from __future__ import annotations

import json
import re
from datetime import date
from typing import Any

from ..llm import LLMCallError, LLMResponseFormatError, LLMProvider, load_prompt
from .textutil import number_tokens

_ALLOWED_PLAN_KEYS = {
    "intent",
    "metric_id",
    "metric_name",
    "dimensions",
    "filters",
    "time_range",
    "granularity",
    "limit",
    "sort",
    "ambiguity",
}
_FORBIDDEN_KEY_NAMES = {"sql", "generated_sql", "query_sql", "sql_query", "statement"}
_SQL_PATTERNS = [
    re.compile(r"(?is)\bselect\b.{0,200}\bfrom\b"),
    re.compile(r"(?is)^\s*with\b.{0,200}\bselect\b"),
    re.compile(r"(?is)\b(insert\s+into|delete\s+from|update\s+\w+\s+set|drop\s+table|create\s+table|alter\s+table|truncate\s+table)\b"),
]


def _object_contains_sql(obj: Any) -> bool:
    if isinstance(obj, dict):
        for k, v in obj.items():
            if isinstance(k, str) and k.strip().lower() in _FORBIDDEN_KEY_NAMES:
                return True
            if _object_contains_sql(v):
                return True
        return False
    if isinstance(obj, list):
        return any(_object_contains_sql(x) for x in obj)
    if isinstance(obj, str):
        return any(p.search(obj) for p in _SQL_PATTERNS)
    return False


def build_catalog_for_prompt(
    active_metrics: list[dict[str, Any]], glossary: list[dict[str, Any]]
) -> dict[str, Any]:
    """发送给模型的受限摘要：口径 id/名称/别名/定义/维度/时间字段/单位 + 术语表。"""
    metrics_payload = []
    for m in active_metrics:
        metrics_payload.append(
            {
                "id": m.get("id"),
                "name": m.get("name"),
                "aliases": m.get("aliases") or [],
                "definition": m.get("definition") or "",
                "dimensions": [
                    {"code": d.get("code"), "name": d.get("name")}
                    for d in (m.get("dimensions") or [])
                    if isinstance(d, dict)
                ],
                "time_field": m.get("time_field"),
                "unit": m.get("unit"),
            }
        )
    glossary_payload = [
        {
            "term": g.get("term"),
            "aliases": g.get("aliases") or [],
            "definition": g.get("definition") or "",
            "related_metric_ids": g.get("related_metric_ids") or [],
            "compare_with": g.get("compare_with") or [],
        }
        for g in glossary
    ]
    return {"metrics": metrics_payload, "glossary": glossary_payload}


def parse_plan_with_llm(
    provider: LLMProvider,
    question: str,
    active_metrics: list[dict[str, Any]],
    glossary: list[dict[str, Any]],
    today: date,
) -> dict[str, Any]:
    """调用 LLM 输出 QueryPlan 语义 JSON（未做业务校验，调用方须经 validator）。"""
    if provider is None:
        raise LLMCallError("未配置 LLM Provider")
    system_prompt = load_prompt("nlq_plan_system")
    catalog = build_catalog_for_prompt(active_metrics, glossary)
    system_prompt = (
        system_prompt
        + "\n\n口径目录（JSON）：\n"
        + json.dumps(catalog, ensure_ascii=False)
    )
    user_prompt = (
        f"运行基准日期(as_of)：{today.isoformat()}\n"
        f"用户问题：{question}\n"
        "请仅输出一个 JSON 对象（QueryPlan 语义字段，不要包含 SQL 或解释文字）。"
    )
    data = provider.chat_json(system_prompt, user_prompt, temperature=0.0)
    if not isinstance(data, dict):
        raise LLMResponseFormatError("模型返回的 QueryPlan 不是 JSON 对象")
    unknown = [k for k in data.keys() if k not in _ALLOWED_PLAN_KEYS]
    if unknown:
        raise LLMResponseFormatError(f"模型输出包含不允许的字段：{', '.join(map(str, unknown))}")
    if _object_contains_sql(data):
        raise LLMResponseFormatError("模型输出包含 SQL 语句，违反契约（LLM 不得输出 SQL）")
    if data.get("intent") not in ("ask_metric", "explain_concept", "other"):
        raise LLMResponseFormatError(f"模型输出的 intent 非法：{data.get('intent')!r}")
    return data


def polish_summary_with_llm(
    provider: LLMProvider,
    question: str,
    metric_name: str,
    original_summary: str,
) -> str:
    """LLM 仅改写 summary 措辞；返回改写文本（数字一致性由调用方校验）。"""
    system_prompt = load_prompt("summary_rewrite")
    user_prompt = (
        f"用户问题：{question}\n"
        f"口径：{metric_name}\n"
        f"原始摘要：{original_summary}\n"
        "请只输出润色后的中文摘要纯文本，保留全部数字与口径名称。"
    )
    return provider.chat_text(system_prompt, user_prompt, temperature=0.0).strip()


def numbers_consistent(original: str, rewritten: str) -> bool:
    """校验改写前后数字完全一致（忽略顺序）。"""
    return sorted(number_tokens(original)) == sorted(number_tokens(rewritten))
