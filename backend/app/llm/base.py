"""LLM Provider 公共基础：Protocol、统一异常、HTTP 调用与严格 JSON 解析。

契约见 docs/CONTRACT.md §11.2。
"""
from __future__ import annotations

import json
import re
from typing import Any, Protocol, runtime_checkable

import httpx


@runtime_checkable
class LLMProvider(Protocol):
    name: str

    def is_configured(self) -> bool: ...

    def chat_text(self, system_prompt: str, user_prompt: str, *, temperature: float = 0.0) -> str: ...

    def chat_json(self, system_prompt: str, user_prompt: str, *, temperature: float = 0.0) -> dict: ...


class LLMCallError(Exception):
    """网络异常、超时、HTTP 非 2xx 等模型调用失败。"""


class LLMResponseFormatError(Exception):
    """模型响应 JSON 解析失败或结构不符合要求。"""


_FENCE_FULL_RE = re.compile(r"^```(?:json|JSON)?\s*\n?(.*?)\n?```$", re.S)
_FENCE_SEARCH_RE = re.compile(r"```(?:json|JSON)?\s*\n?(.*?)\n?```", re.S)


def strip_code_fence(text: str) -> str:
    """去除 Markdown 代码围栏（```json ... ``` 或 ``` ... ```）。"""
    s = (text or "").strip()
    m = _FENCE_FULL_RE.match(s)
    if m:
        return m.group(1).strip()
    m = _FENCE_SEARCH_RE.search(s)
    if m:
        return m.group(1).strip()
    return s


def parse_json_object(text: str) -> dict[str, Any]:
    """严格解析模型输出为 JSON 对象：去围栏后 json.loads，非 dict 抛 LLMResponseFormatError。"""
    raw = strip_code_fence(text)
    if not raw:
        raise LLMResponseFormatError("模型返回内容为空，无法解析为 JSON 对象")
    try:
        data = json.loads(raw)
    except Exception as exc:  # noqa: BLE001 - 统一转成契约异常
        raise LLMResponseFormatError(f"模型返回内容不是合法 JSON：{exc}") from exc
    if not isinstance(data, dict):
        raise LLMResponseFormatError("模型返回的 JSON 不是对象（dict）")
    return data


class _HTTPProviderBase:
    """OpenAI 兼容 / Ollama 共用的 HTTP POST 与异常映射。"""

    name = ""

    def __init__(
        self,
        *,
        base_url: str,
        model: str,
        timeout_s: float = 30,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        self.base_url = (base_url or "").strip()
        self.model = (model or "").strip()
        try:
            self.timeout_s = float(timeout_s) if timeout_s is not None else 30.0
        except (TypeError, ValueError):
            self.timeout_s = 30.0
        if self.timeout_s <= 0:
            self.timeout_s = 30.0
        self._transport = transport

    def is_configured(self) -> bool:
        return bool(self.base_url and self.model)

    # --- 子类实现 ---
    def _build_request(
        self, system_prompt: str, user_prompt: str, temperature: float, json_mode: bool
    ) -> tuple[str, dict[str, Any], dict[str, str]]:
        raise NotImplementedError

    def _extract_content(self, data: dict[str, Any]) -> str:
        raise NotImplementedError

    # --- 公共 ---
    def _post_json(self, url: str, payload: dict[str, Any], headers: dict[str, str]) -> dict[str, Any]:
        if not self.is_configured():
            raise LLMCallError("LLM Provider 未配置完成（缺少 base_url 或 model）")
        try:
            with httpx.Client(timeout=self.timeout_s, transport=self._transport) as client:
                resp = client.post(url, json=payload, headers=headers)
        except httpx.TimeoutException as exc:
            raise LLMCallError(f"模型调用超时（超过 {self.timeout_s:g} 秒）") from exc
        except httpx.HTTPError as exc:
            raise LLMCallError(f"模型调用网络错误：{exc}") from exc
        except Exception as exc:  # noqa: BLE001 - 兜底转契约异常
            raise LLMCallError(f"模型调用失败：{exc}") from exc

        if resp.status_code < 200 or resp.status_code >= 300:
            snippet = (resp.text or "").strip().replace("\n", " ")[:200]
            detail = f"：{snippet}" if snippet else ""
            raise LLMCallError(f"模型服务返回 HTTP {resp.status_code}{detail}")
        try:
            data = resp.json()
        except Exception as exc:  # noqa: BLE001
            raise LLMResponseFormatError(f"模型响应不是合法 JSON：{exc}") from exc
        if not isinstance(data, dict):
            raise LLMResponseFormatError("模型响应 JSON 结构非法（顶层不是对象）")
        return data

    def chat_text(self, system_prompt: str, user_prompt: str, *, temperature: float = 0.0) -> str:
        url, payload, headers = self._build_request(system_prompt, user_prompt, temperature, False)
        data = self._post_json(url, payload, headers)
        content = self._extract_content(data)
        if not isinstance(content, str) or not content.strip():
            raise LLMResponseFormatError("模型响应缺少文本内容")
        return content.strip()

    def chat_json(self, system_prompt: str, user_prompt: str, *, temperature: float = 0.0) -> dict:
        url, payload, headers = self._build_request(system_prompt, user_prompt, temperature, True)
        data = self._post_json(url, payload, headers)
        content = self._extract_content(data)
        if not isinstance(content, str):
            raise LLMResponseFormatError("模型响应缺少文本内容")
        return parse_json_object(content)
