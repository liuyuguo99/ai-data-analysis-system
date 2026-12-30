"""设置接口：GET/PUT /api/settings（LLM 配置 + 护栏参数）。

B0 已实现完整读写（本地 SQLite app_settings），但不会真实调用任何 LLM。
"""
from __future__ import annotations

from typing import Any, Literal, Optional

from fastapi import APIRouter
from pydantic import BaseModel, Field

from .. import config, storage
from .errors import ApiError

router = APIRouter(tags=["settings"])


class LLMSettingsUpdate(BaseModel):
    provider: Optional[Literal["none", "openai_compatible", "ollama"]] = None
    base_url: Optional[str] = None
    api_key: Optional[str] = None          # 写入专用：不传=保持原值；""=清空
    model: Optional[str] = None
    timeout_s: Optional[int] = Field(default=None, ge=1, le=300)


class GuardrailSettingsUpdate(BaseModel):
    query_timeout_s: Optional[int] = Field(default=None, ge=1, le=120)
    max_rows: Optional[int] = Field(default=None, ge=1, le=100000)


class SettingsUpdate(BaseModel):
    llm: Optional[LLMSettingsUpdate] = None
    guardrails: Optional[GuardrailSettingsUpdate] = None


def _mask(api_key: str) -> str:
    if not api_key:
        return ""
    if len(api_key) <= 4:
        return "*" * len(api_key)
    return api_key[:2] + "*" * (len(api_key) - 4) + api_key[-2:]


def _public_payload(con) -> dict[str, Any]:
    llm = storage.get_llm_settings(con)
    guard = storage.get_guardrail_settings(con)
    api_key = llm.get("api_key") or ""
    return {
        "llm": {
            "provider": llm.get("provider", "none"),
            "base_url": llm.get("base_url", ""),
            "api_key_set": bool(api_key),
            "api_key_masked": _mask(api_key),
            "model": llm.get("model", ""),
            "timeout_s": int(llm.get("timeout_s", 30)),
        },
        "guardrails": {
            "query_timeout_s": int(guard.get("query_timeout_s", 15)),
            "max_rows": int(guard.get("max_rows", 1000)),
        },
    }


@router.get("/settings")
def get_settings() -> dict:
    con = storage.get_meta_conn()
    try:
        return _public_payload(con)
    finally:
        con.close()


@router.put("/settings")
def update_settings(body: SettingsUpdate) -> dict:
    con = storage.get_meta_conn()
    try:
        if body.llm is not None:
            current = storage.get_llm_settings(con)
            patch = body.llm.model_dump(exclude_unset=True)
            if "api_key" in patch:
                if patch["api_key"] is None:
                    patch.pop("api_key")
                # "" 表示清空
            current.update(patch)
            provider = current.get("provider", "none")
            if provider not in config.LLM_PROVIDERS:
                raise ApiError("INVALID_SETTINGS", "llm.provider 只能是 none / openai_compatible / ollama", 422)
            current["base_url"] = (current.get("base_url") or "").strip()
            current["model"] = (current.get("model") or "").strip()
            if provider == "openai_compatible":
                if not current["base_url"] or not current["model"]:
                    raise ApiError("INVALID_SETTINGS", "openai_compatible 需要填写 base_url 和 model", 422)
            elif provider == "ollama":
                if not current["base_url"]:
                    current["base_url"] = "http://127.0.0.1:11434"
                if not current["model"]:
                    raise ApiError("INVALID_SETTINGS", "ollama 需要填写 model", 422)
            storage.write_setting(con, "llm_config", current)
        if body.guardrails is not None:
            current_g = storage.get_guardrail_settings(con)
            current_g.update(body.guardrails.model_dump(exclude_unset=True))
            storage.write_setting(con, "guardrails", current_g)
        con.commit()
        return _public_payload(con)
    finally:
        con.close()
