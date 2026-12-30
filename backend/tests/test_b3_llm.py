"""B3 测试：LLM Provider（不联网，使用 httpx.MockTransport 验证请求体/解析/异常）。"""
from __future__ import annotations

import json

import httpx
import pytest

from app import config, storage
from app.llm import (
    DEFAULT_OLLAMA_BASE_URL,
    LLMCallError,
    LLMProvider,
    LLMResponseFormatError,
    OllamaProvider,
    OpenAICompatibleProvider,
    get_provider,
    load_prompt,
    parse_json_object,
    strip_code_fence,
)


@pytest.fixture()
def isolated_meta_db(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "META_DB_PATH", tmp_path / "app.db")
    storage.init_meta_db()
    return tmp_path / "app.db"


def _openai_response(content: str) -> httpx.Response:
    return httpx.Response(200, json={"choices": [{"message": {"content": content}}]})


def _ollama_response(content: str) -> httpx.Response:
    return httpx.Response(200, json={"message": {"content": content}})


def test_strip_code_fence_and_parse_json_object():
    assert strip_code_fence('{"a": 1}') == '{"a": 1}'
    assert strip_code_fence('```json\n{"a": 1}\n```') == '{"a": 1}'
    assert strip_code_fence('```\n{"a": 1}\n```') == '{"a": 1}'
    assert parse_json_object('```json\n{"intent":"ask_metric"}\n```') == {"intent": "ask_metric"}
    assert parse_json_object('前缀 ```json\n{"ok": true}\n``` 后缀') == {"ok": True}
    with pytest.raises(LLMResponseFormatError):
        parse_json_object('[1, 2, 3]')
    with pytest.raises(LLMResponseFormatError):
        parse_json_object("not json")
    with pytest.raises(LLMResponseFormatError):
        parse_json_object("")


def test_openai_compatible_chat_json_request_body_and_parse():
    captured = {}

    def handler(request: httpx.Request) -> httpx.Response:
        captured["url"] = str(request.url)
        captured["headers"] = dict(request.headers)
        captured["body"] = json.loads(request.content.decode("utf-8"))
        return _openai_response('```json\n{"intent": "ask_metric", "metric_id": "m_case_volume"}\n```')

    transport = httpx.MockTransport(handler)
    provider = OpenAICompatibleProvider(
        base_url="https://api.example.com/v1/",
        api_key="sk-test-123456",
        model="demo-model",
        timeout_s=12,
        transport=transport,
    )
    assert isinstance(provider, LLMProvider)
    assert provider.name == "openai_compatible"
    assert provider.is_configured() is True

    data = provider.chat_json("sys", "user", temperature=0.2)
    assert data == {"intent": "ask_metric", "metric_id": "m_case_volume"}
    assert captured["url"] == "https://api.example.com/v1/chat/completions"
    assert captured["headers"]["authorization"] == "Bearer sk-test-123456"
    assert captured["headers"]["content-type"] == "application/json"
    body = captured["body"]
    assert body["model"] == "demo-model"
    assert body["temperature"] == 0.2
    assert body["response_format"] == {"type": "json_object"}
    assert body["messages"] == [
        {"role": "system", "content": "sys"},
        {"role": "user", "content": "user"},
    ]


def test_openai_compatible_chat_text_no_response_format():
    captured = {}

    def handler(request: httpx.Request) -> httpx.Response:
        captured["body"] = json.loads(request.content.decode("utf-8"))
        return _openai_response("纯文本结果")

    provider = OpenAICompatibleProvider(
        base_url="https://api.example.com/v1",
        api_key="k",
        model="m",
        transport=httpx.MockTransport(handler),
    )
    assert provider.chat_text("sys", "user") == "纯文本结果"
    assert "response_format" not in captured["body"]


def test_openai_compatible_http_error_and_timeout():
    def handler_500(request: httpx.Request) -> httpx.Response:
        return httpx.Response(500, text="upstream boom")

    provider_500 = OpenAICompatibleProvider(
        base_url="https://api.example.com/v1",
        api_key="k",
        model="m",
        transport=httpx.MockTransport(handler_500),
    )
    with pytest.raises(LLMCallError) as exc_info:
        provider_500.chat_text("s", "u")
    assert "500" in str(exc_info.value)

    def handler_timeout(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("timed out", request=request)

    provider_timeout = OpenAICompatibleProvider(
        base_url="https://api.example.com/v1",
        api_key="k",
        model="m",
        timeout_s=5,
        transport=httpx.MockTransport(handler_timeout),
    )
    with pytest.raises(LLMCallError):
        provider_timeout.chat_json("s", "u")


def test_openai_compatible_bad_response_format():
    def handler_missing(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"choices": []})

    p1 = OpenAICompatibleProvider(
        base_url="https://api.example.com/v1",
        model="m",
        transport=httpx.MockTransport(handler_missing),
    )
    with pytest.raises(LLMResponseFormatError):
        p1.chat_text("s", "u")

    def handler_not_json(request: httpx.Request) -> httpx.Response:
        return _openai_response("这不是 JSON")

    p2 = OpenAICompatibleProvider(
        base_url="https://api.example.com/v1",
        model="m",
        transport=httpx.MockTransport(handler_not_json),
    )
    with pytest.raises(LLMResponseFormatError):
        p2.chat_json("s", "u")

    def handler_list_json(request: httpx.Request) -> httpx.Response:
        return _openai_response("[1,2]")

    p3 = OpenAICompatibleProvider(
        base_url="https://api.example.com/v1",
        model="m",
        transport=httpx.MockTransport(handler_list_json),
    )
    with pytest.raises(LLMResponseFormatError):
        p3.chat_json("s", "u")


def test_ollama_chat_json_and_text_requests():
    captured = {}

    def handler(request: httpx.Request) -> httpx.Response:
        captured["url"] = str(request.url)
        captured["body"] = json.loads(request.content.decode("utf-8"))
        return _ollama_response('{"ok": true}')

    provider = OllamaProvider(
        base_url="http://127.0.0.1:11434/",
        model="qwen-demo",
        timeout_s=20,
        transport=httpx.MockTransport(handler),
    )
    assert isinstance(provider, LLMProvider)
    assert provider.name == "ollama"
    assert provider.is_configured() is True
    assert provider.chat_json("sys", "user", temperature=0.1) == {"ok": True}
    assert captured["url"] == "http://127.0.0.1:11434/api/chat"
    body = captured["body"]
    assert body["model"] == "qwen-demo"
    assert body["stream"] is False
    assert body["format"] == "json"
    assert body["options"] == {"temperature": 0.1}
    assert body["messages"] == [
        {"role": "system", "content": "sys"},
        {"role": "user", "content": "user"},
    ]

    captured.clear()
    provider.chat_text("sys", "user")
    assert "format" not in captured["body"]


def test_ollama_error_and_bad_payload():
    def handler_503(request: httpx.Request) -> httpx.Response:
        return httpx.Response(503, text="model loading")

    p = OllamaProvider(base_url="http://127.0.0.1:11434", model="m", transport=httpx.MockTransport(handler_503))
    with pytest.raises(LLMCallError):
        p.chat_text("s", "u")

    def handler_bad(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"done": True})

    p2 = OllamaProvider(base_url="http://127.0.0.1:11434", model="m", transport=httpx.MockTransport(handler_bad))
    with pytest.raises(LLMResponseFormatError):
        p2.chat_json("s", "u")


def test_get_provider_variants_and_meta_db(isolated_meta_db):
    # 默认 provider=none → None（不抛错）
    assert get_provider() is None
    assert get_provider({"provider": "none"}) is None
    assert get_provider({}) is None
    assert get_provider({"provider": "unknown"}) is None

    # 未配置完成返回 None
    assert get_provider({"provider": "openai_compatible", "base_url": "", "model": "m"}) is None
    assert get_provider({"provider": "openai_compatible", "base_url": "http://x/v1", "model": ""}) is None
    assert get_provider({"provider": "ollama", "base_url": "", "model": ""}) is None

    p_openai = get_provider(
        {
            "provider": "openai_compatible",
            "base_url": "https://api.example.com/v1",
            "api_key": "sk-x",
            "model": "demo",
            "timeout_s": 9,
        }
    )
    assert isinstance(p_openai, OpenAICompatibleProvider)
    assert p_openai.is_configured() is True
    assert p_openai.model == "demo"
    assert p_openai.timeout_s == 9.0

    p_ollama = get_provider({"provider": "ollama", "base_url": "", "model": "qwen"})
    assert isinstance(p_ollama, OllamaProvider)
    assert p_ollama.base_url == DEFAULT_OLLAMA_BASE_URL
    assert p_ollama.model == "qwen"

    # 从 meta DB app_settings.llm_config 读取
    con = storage.get_meta_conn()
    try:
        storage.write_setting(
            con,
            "llm_config",
            {
                "provider": "openai_compatible",
                "base_url": "https://api.example.com/v1",
                "api_key": "sk-db",
                "model": "db-model",
                "timeout_s": 30,
            },
        )
        con.commit()
    finally:
        con.close()
    p_from_db = get_provider()
    assert isinstance(p_from_db, OpenAICompatibleProvider)
    assert p_from_db.model == "db-model"
    assert p_from_db.api_key == "sk-db"

    # 不完整配置（缺 model）也不抛错，返回 None
    con = storage.get_meta_conn()
    try:
        storage.write_setting(con, "llm_config", {"provider": "openai_compatible", "base_url": "x", "model": ""})
        con.commit()
    finally:
        con.close()
    assert get_provider() is None


def test_prompt_files_exist_and_cover_allowed_uses():
    for name in (
        "nlq_plan_system",
        "summary_rewrite",
        "concept_polish",
        "metric_draft_polish",
        "health_rule_suggest",
        "nlq_plan_system.txt",
    ):
        text = load_prompt(name)
        assert text and len(text) > 20
    assert "禁止" in load_prompt("nlq_plan_system")
    assert "数字" in load_prompt("summary_rewrite")
