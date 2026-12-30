"""LLM Provider 抽象与实现（B3）。

配置来源：SQLite app_settings.llm_config（经 GET/PUT /api/settings 读写）：
    provider: "none" | "openai_compatible" | "ollama"
    base_url: OpenAI 兼容 API 形如 https://host/v1；Ollama 默认 http://127.0.0.1:11434
    api_key:  仅 openai_compatible 使用；本地存储，GET 接口不回传明文
    model:    模型名
    timeout_s: 请求超时秒数（默认 30）

Provider 接口（Protocol）：
    is_configured() -> bool
    chat_text(system_prompt, user_prompt, *, temperature=0.0) -> str
    chat_json(system_prompt, user_prompt, *, temperature=0.0) -> dict   # 严格 JSON 解析校验

硬规则（docs/CONTRACT.md §11.3）：
- LLM 只做意图解析、口径草案命名/定义润色、概念解释润色、答案文字改写、体检候选建议；
- 不写 SQL、不算数、不改口径；
- 云端调用只发送问题/口径定义/受限样本，不发送全量数据；
- provider=none 时所有模块必须由确定性规则兜底，不得报错。
prompts 存放在 backend/app/llm/prompts/。
"""
from __future__ import annotations

from typing import Any

from .. import storage
from .base import (
    LLMCallError,
    LLMProvider,
    LLMResponseFormatError,
    parse_json_object,
    strip_code_fence,
)
from .ollama import DEFAULT_OLLAMA_BASE_URL, OllamaProvider
from .openai_compatible import OpenAICompatibleProvider
from .prompts import load_prompt

__all__ = [
    "LLMProvider",
    "LLMCallError",
    "LLMResponseFormatError",
    "OpenAICompatibleProvider",
    "OllamaProvider",
    "DEFAULT_OLLAMA_BASE_URL",
    "get_provider",
    "load_prompt",
    "strip_code_fence",
    "parse_json_object",
]


def _load_llm_settings() -> dict[str, Any]:
    try:
        con = storage.get_meta_conn()
    except Exception:
        return {}
    try:
        return storage.get_llm_settings(con)
    except Exception:
        return {}
    finally:
        con.close()


def get_provider(settings: dict | None = None) -> LLMProvider | None:
    """根据 llm 配置构造 Provider。

    - settings 为 None 时从 SQLite meta DB `app_settings.llm_config` 读取；
    - provider == "none" 或未配置完成（缺 base_url/model）返回 None，绝不抛错；
    - 未知 provider 返回 None。
    """
    if settings is None:
        settings = _load_llm_settings()
    if not isinstance(settings, dict):
        return None

    provider = str(settings.get("provider") or "none").strip()
    if provider == "none" or not provider:
        return None

    base_url = str(settings.get("base_url") or "").strip()
    model = str(settings.get("model") or "").strip()
    api_key = str(settings.get("api_key") or "")
    timeout_s = settings.get("timeout_s", 30)

    if provider == "openai_compatible":
        if not base_url or not model:
            return None
        return OpenAICompatibleProvider(
            base_url=base_url,
            api_key=api_key,
            model=model,
            timeout_s=timeout_s,
        )
    if provider == "ollama":
        if not base_url:
            base_url = DEFAULT_OLLAMA_BASE_URL
        if not model:
            return None
        return OllamaProvider(base_url=base_url, model=model, timeout_s=timeout_s)
    return None
