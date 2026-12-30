"""SQL 导入草案的可选 LLM 润色（B2）。

- 仅在 app_settings.llm_config.provider != "none" 时尝试调用；provider="none" 时不导入、不调用；
- 懒导入 `from app.llm import get_provider`（B3 实现）；未就绪/ImportError/返回 None 时回退规则草案并 warning；
- 只润色 name / aliases / definition，绝不修改 formula / source_sql / filters / time_field 等字段；
- 调用异常或返回格式错误一律回退规则草案，并在 warnings 中注明。
"""
from __future__ import annotations

import inspect
import json
from pathlib import Path
from typing import Any

_PROMPT_PATH = Path(__file__).resolve().parent / "prompts" / "import_sql_polish.md"

_FALLBACK_SYSTEM_PROMPT = (
    "你是政务数据口径命名助手。只允许输出 JSON 对象 "
    '{"drafts":[{"draft_id":"...","name":"...","aliases":["..."],"definition":"..."}]}，'
    "只润色 name/aliases/definition（中文、name 不超过 100 字），"
    "禁止输出或修改 formula、source_sql、filters、time_field、base_table 等任何其他字段，"
    "不得编造业务含义。不要输出 Markdown 代码围栏。"
)


def load_system_prompt() -> str:
    try:
        text = _PROMPT_PATH.read_text(encoding="utf-8").strip()
        if text:
            return text
    except OSError:
        pass
    return _FALLBACK_SYSTEM_PROMPT


def _short(exc: Exception, limit: int = 160) -> str:
    text = " ".join(str(exc).split())
    return text[:limit] + ("…" if len(text) > limit else "")


def _build_provider(settings: dict[str, Any], con: Any = None) -> Any:
    """懒加载 B3 的 provider 工厂；兼容 get_provider(settings) / get_provider() / get_provider(con)。"""
    try:
        from ..llm import get_provider  # type: ignore[attr-defined]
    except Exception:  # noqa: BLE001  (ImportError 或 B3 尚未实现)
        return None
    if not callable(get_provider):
        return None
    try:
        sig = inspect.signature(get_provider)
        params = [
            p for p in sig.parameters.values()
            if p.kind in (inspect.Parameter.POSITIONAL_ONLY, inspect.Parameter.POSITIONAL_OR_KEYWORD)
        ]
    except (TypeError, ValueError):
        params = []
    try:
        if len(params) == 0:
            return get_provider()
        first = params[0].name.lower()
        if first in {"con", "conn", "connection", "meta_conn"}:
            return get_provider(con)
        if len(params) >= 2:
            return get_provider(settings, con)
        return get_provider(settings)
    except Exception:  # noqa: BLE001
        return None


def _summarize_drafts(drafts: list[dict[str, Any]]) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for d in drafts:
        out.append({
            "draft_id": d.get("draft_id"),
            "name": d.get("name"),
            "aliases": d.get("aliases"),
            "definition": d.get("definition"),
            "base_table": d.get("base_table"),
            "base_joins": d.get("base_joins"),
            "dimensions": d.get("dimensions"),
            "filters": d.get("filters"),
            "time_field": d.get("time_field"),
            "formula": d.get("formula"),
            "source_tables": d.get("source_tables"),
            "source_sql": (d.get("source_sql") or "")[:2000],
        })
    return out


def polish_drafts(
    drafts: list[dict[str, Any]],
    settings: dict[str, Any],
    con: Any = None,
) -> dict[str, Any]:
    """尝试用 LLM 润色草案的 name/aliases/definition。

    返回 {"applied_ids": [draft_id...], "global_warnings": [...], "draft_warnings": {draft_id: [...]}}。
    """
    result: dict[str, Any] = {"applied_ids": [], "global_warnings": [], "draft_warnings": {}}
    provider_name = str(settings.get("provider") or "none").strip()
    if provider_name == "none" or not drafts:
        return result

    provider = _build_provider(settings, con)
    if provider is None:
        result["global_warnings"].append("LLM 提供方未就绪（get_provider 不可用或初始化失败），已回退规则草案")
        return result
    try:
        configured = provider.is_configured() if hasattr(provider, "is_configured") else True
        if not configured:
            result["global_warnings"].append("LLM 配置不完整（is_configured=false），已回退规则草案")
            return result
    except Exception:  # noqa: BLE001
        result["global_warnings"].append("LLM 提供方状态检查失败，已回退规则草案")
        return result

    system_prompt = load_system_prompt()
    user_prompt = (
        "请润色以下 SQL 导入草案的 name/aliases/definition，只返回 JSON：\n"
        + json.dumps({"drafts": _summarize_drafts(drafts)}, ensure_ascii=False)
    )
    try:
        data = provider.chat_json(system_prompt, user_prompt)
    except Exception as exc:  # noqa: BLE001
        result["global_warnings"].append(f"LLM 润色调用失败，已回退规则草案：{_short(exc)}")
        return result
    if not isinstance(data, dict):
        result["global_warnings"].append("LLM 润色返回格式不合规（非 JSON 对象），已回退规则草案")
        return result
    items = data.get("drafts")
    if not isinstance(items, list):
        result["global_warnings"].append("LLM 润色返回格式不合规（缺少 drafts 数组），已回退规则草案")
        return result

    by_id = {str(d.get("draft_id")): d for d in drafts}
    used_ids: set[str] = set()
    for item in items:
        if not isinstance(item, dict):
            continue
        did = item.get("draft_id")
        if not isinstance(did, str) or did not in by_id or did in used_ids:
            continue
        draft = by_id[did]
        touched = False
        # name
        name = item.get("name")
        if name is not None:
            if isinstance(name, str) and name.strip() and len(name.strip()) <= 100:
                draft["name"] = name.strip()
                touched = True
            else:
                result["draft_warnings"].setdefault(did, []).append(
                    "LLM 润色后的 name 不合规（为空或超过 100 字），已保留原名称"
                )
        # aliases
        aliases = item.get("aliases")
        if aliases is not None:
            clean: list[str] = []
            if isinstance(aliases, list):
                for a in aliases:
                    if isinstance(a, str):
                        s = a.strip()
                        if s and s not in clean:
                            clean.append(s)
            if clean:
                draft["aliases"] = clean
                touched = True
            else:
                result["draft_warnings"].setdefault(did, []).append(
                    "LLM 润色后的 aliases 不合规，已保留原别名"
                )
        # definition
        definition = item.get("definition")
        if definition is not None:
            if isinstance(definition, str) and definition.strip():
                draft["definition"] = definition.strip()
                touched = True
            else:
                result["draft_warnings"].setdefault(did, []).append(
                    "LLM 润色后的 definition 为空，已保留原定义"
                )
        if touched:
            used_ids.add(did)
            result["applied_ids"].append(did)

    if not result["applied_ids"]:
        result["global_warnings"].append("LLM 润色返回内容不合规，未应用任何润色，已回退规则草案")
        return result
    for d in drafts:
        did = str(d.get("draft_id"))
        if did not in used_ids:
            result["draft_warnings"].setdefault(did, []).append(
                "LLM 未返回该草案的有效润色结果，已保留规则草案"
            )
    return result
