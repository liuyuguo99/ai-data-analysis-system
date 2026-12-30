"""本地 Ollama Provider（契约 docs/CONTRACT.md §11.2）。"""
from __future__ import annotations

from typing import Any

import httpx

from .base import LLMResponseFormatError, _HTTPProviderBase

DEFAULT_OLLAMA_BASE_URL = "http://127.0.0.1:11434"


class OllamaProvider(_HTTPProviderBase):
    name = "ollama"

    def __init__(
        self,
        base_url: str = DEFAULT_OLLAMA_BASE_URL,
        model: str = "",
        timeout_s: float = 30,
        *,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        base = (base_url or "").strip() or DEFAULT_OLLAMA_BASE_URL
        super().__init__(base_url=base, model=model, timeout_s=timeout_s, transport=transport)
        self.base_url = base

    def _build_request(
        self, system_prompt: str, user_prompt: str, temperature: float, json_mode: bool
    ) -> tuple[str, dict[str, Any], dict[str, str]]:
        url = f"{self.base_url.rstrip('/')}/api/chat"
        payload: dict[str, Any] = {
            "model": self.model,
            "messages": [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_prompt},
            ],
            "stream": False,
            "options": {"temperature": temperature},
        }
        if json_mode:
            payload["format"] = "json"
        headers = {"Content-Type": "application/json"}
        return url, payload, headers

    def _extract_content(self, data: dict[str, Any]) -> str:
        message = data.get("message")
        content = message.get("content") if isinstance(message, dict) else None
        if not isinstance(content, str):
            raise LLMResponseFormatError("Ollama 响应缺少 message.content")
        return content
