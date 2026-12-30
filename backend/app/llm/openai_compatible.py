"""OpenAI 兼容 API Provider（契约 docs/CONTRACT.md §11.2）。"""
from __future__ import annotations

from typing import Any

import httpx

from .base import LLMResponseFormatError, _HTTPProviderBase


class OpenAICompatibleProvider(_HTTPProviderBase):
    name = "openai_compatible"

    def __init__(
        self,
        base_url: str = "",
        api_key: str = "",
        model: str = "",
        timeout_s: float = 30,
        *,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        super().__init__(base_url=base_url, model=model, timeout_s=timeout_s, transport=transport)
        self.api_key = api_key or ""

    def _build_request(
        self, system_prompt: str, user_prompt: str, temperature: float, json_mode: bool
    ) -> tuple[str, dict[str, Any], dict[str, str]]:
        url = f"{self.base_url.rstrip('/')}/chat/completions"
        payload: dict[str, Any] = {
            "model": self.model,
            "messages": [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_prompt},
            ],
            "temperature": temperature,
        }
        if json_mode:
            payload["response_format"] = {"type": "json_object"}
        headers = {
            "Authorization": f"Bearer {self.api_key}",
            "Content-Type": "application/json",
        }
        return url, payload, headers

    def _extract_content(self, data: dict[str, Any]) -> str:
        choices = data.get("choices")
        if not isinstance(choices, list) or not choices:
            raise LLMResponseFormatError("OpenAI 兼容响应缺少 choices")
        first = choices[0]
        message = first.get("message") if isinstance(first, dict) else None
        content = message.get("content") if isinstance(message, dict) else None
        if not isinstance(content, str):
            raise LLMResponseFormatError("OpenAI 兼容响应缺少 choices[0].message.content")
        return content
