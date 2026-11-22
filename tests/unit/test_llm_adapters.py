import json

import httpx
import pytest

from app.domain.enums import LLMProviderType as T
from app.infrastructure.providers.llm.adapters import (
    LLMError,
    ProviderConnection,
    build_adapter,
    gemini_schema,
    parse_json_object,
)

SCHEMA = {"type": "object", "additionalProperties": False, "required": ["a"],
          "properties": {"a": {"type": "string"},
                         "items": {"type": "array", "items": {
                             "type": "object", "additionalProperties": False,
                             "properties": {"n": {"type": "number"}}}}}}


def adapter(ptype, handler, **kw):
    conn = ProviderConnection(provider_type=ptype, model=kw.pop("model", "m-1"),
                              base_url=kw.pop("base_url", None), api_key=kw.pop("api_key", "k"),
                              params=kw.pop("params", {}))
    return build_adapter(conn, transport=httpx.MockTransport(handler))


async def call(a):
    return await a.complete_json(system="sys", user="usr", json_schema=SCHEMA, timeout=5,
                                 schema_name="thing")


async def test_anthropic_request_and_response():
    seen = []

    def h(req):
        seen.append(req)
        return httpx.Response(200, json={
            "model": "claude-opus-5-5", "stop_reason": "end_turn",
            "content": [{"type": "thinking", "thinking": "..."},
                        {"type": "text", "text": '{"a": "x"}'}],
            "usage": {"input_tokens": 11, "output_tokens": 3}})
    a = adapter(T.ANTHROPIC, h, params={"temperature": 0.2, "max_tokens": 1000})
    r = await call(a)
    assert r.data == {"a": "x"} and r.total_tokens == 14
    req = seen[0]
    body = json.loads(req.content)
    assert str(req.url) == "https://api.anthropic.com/v1/messages"
    assert req.headers["x-api-key"] == "k" and req.headers["anthropic-version"] == "2023-06-01"
    assert body["system"] == "sys" and body["messages"] == [{"role": "user", "content": "usr"}]
    assert body["max_tokens"] == 1000 and "temperature" not in body
    assert body["output_config"] == {"format": {"type": "json_schema", "schema": SCHEMA}}


@pytest.mark.parametrize("stop,code", [("refusal", "LLM_REFUSED"), ("max_tokens", "LLM_BAD_OUTPUT")])
async def test_anthropic_stop_reasons(stop, code):
    a = adapter(T.ANTHROPIC, lambda req: httpx.Response(200, json={
        "stop_reason": stop, "content": [{"type": "text", "text": "{}"}]}))
    with pytest.raises(LLMError) as e:
        await call(a)
    assert e.value.code == code


async def test_openai_strict_json_schema():
    seen = []

    def h(req):
        seen.append(json.loads(req.content))
        return httpx.Response(200, json={
            "model": "gpt-4.1", "choices": [{"message": {"content": '{"a": "y"}'},
                                             "finish_reason": "stop"}],
            "usage": {"prompt_tokens": 7, "completion_tokens": 2}})
    a = adapter(T.OPENAI, h, params={"temperature": 0})
    r = await call(a)
    assert r.data == {"a": "y"} and r.input_tokens == 7
    body = seen[0]
    assert body["response_format"]["type"] == "json_schema"
    assert body["response_format"]["json_schema"] == {"name": "thing", "schema": SCHEMA,
                                                      "strict": True}
    assert body["messages"][0] == {"role": "system", "content": "sys"}
    assert body["temperature"] == 0 and "max_completion_tokens" in body


async def test_openai_refusal():
    a = adapter(T.OPENAI, lambda req: httpx.Response(200, json={
        "choices": [{"message": {"content": None, "refusal": "no"}}]}))
    with pytest.raises(LLMError) as e:
        await call(a)
    assert e.value.code == "LLM_REFUSED"


async def test_openai_compatible_falls_back_to_json_object():
    bodies = []

    def h(req):
        body = json.loads(req.content)
        bodies.append(body)
        if body["response_format"]["type"] == "json_schema":
            return httpx.Response(400, json={"error": {"message": "json_schema unsupported"}})
        return httpx.Response(200, json={"choices": [{"message": {
            "content": '```json\n{"a": "z"}\n```'}}]})
    a = adapter(T.OPENAI_COMPATIBLE, h, base_url="http://llm.local/v1", api_key=None)
    r = await call(a)
    assert r.data == {"a": "z"}
    assert [b["response_format"]["type"] for b in bodies] == ["json_schema", "json_object"]
    assert "JSON schema" in bodies[1]["messages"][0]["content"] and "max_tokens" in bodies[1]


async def test_gemini_request_shape():
    seen = []

    def h(req):
        seen.append(req)
        return httpx.Response(200, json={
            "candidates": [{"content": {"parts": [{"text": '{"a": "g"}'}]},
                            "finishReason": "STOP"}],
            "usageMetadata": {"promptTokenCount": 5, "candidatesTokenCount": 1}})
    a = adapter(T.GEMINI, h, model="gemini-2.5-flash")
    r = await call(a)
    assert r.data == {"a": "g"} and r.total_tokens == 6
    req = seen[0]
    assert req.url.path == "/v1beta/models/gemini-2.5-flash:generateContent"
    assert req.headers["x-goog-api-key"] == "k"
    cfg = json.loads(req.content)["generationConfig"]
    assert cfg["responseMimeType"] == "application/json"
    assert cfg["responseSchema"]["type"] == "OBJECT"
    assert "additionalProperties" not in json.dumps(cfg["responseSchema"])


async def test_gemini_blocked_prompt():
    a = adapter(T.GEMINI, lambda req: httpx.Response(200, json={
        "promptFeedback": {"blockReason": "SAFETY"}}))
    with pytest.raises(LLMError) as e:
        await call(a)
    assert e.value.code == "LLM_REFUSED"


async def test_ollama_request_shape():
    seen = []

    def h(req):
        seen.append(req)
        return httpx.Response(200, json={"model": "llama3.1", "message": {
            "role": "assistant", "content": '{"a": "o"}'}, "prompt_eval_count": 9,
            "eval_count": 4})
    a = adapter(T.OLLAMA, h, model="llama3.1", api_key=None, base_url="http://ollama:11434")
    r = await call(a)
    assert r.data == {"a": "o"} and r.total_tokens == 13
    body = json.loads(seen[0].content)
    assert str(seen[0].url) == "http://ollama:11434/api/chat"
    assert body["stream"] is False and body["format"] == SCHEMA
    assert body["options"]["temperature"] == 0


@pytest.mark.parametrize("status,code", [(401, "LLM_AUTH_FAILED"), (400, "LLM_PROVIDER_ERROR"),
                                         (429, "LLM_RATE_LIMITED")])
async def test_http_errors(status, code, monkeypatch):
    import app.infrastructure.providers.llm.adapters as mod

    async def no_sleep(_):
        return None
    monkeypatch.setattr(mod.asyncio, "sleep", no_sleep)
    a = adapter(T.OPENAI, lambda req: httpx.Response(status, json={"error": {"message": "x"}}))
    with pytest.raises(LLMError) as e:
        await call(a)
    assert e.value.code == code


async def test_connection_error_and_timeout():
    def boom(req):
        raise httpx.ConnectError("refused", request=req)

    def slow(req):
        raise httpx.ReadTimeout("slow", request=req)
    with pytest.raises(LLMError) as e:
        await call(adapter(T.OLLAMA, boom, api_key=None))
    assert e.value.code == "LLM_PROVIDER_ERROR"
    with pytest.raises(LLMError) as e:
        await call(adapter(T.OLLAMA, slow, api_key=None))
    assert e.value.code == "LLM_TIMEOUT"


def test_parse_json_object_variants():
    assert parse_json_object('{"a": 1}') == {"a": 1}
    assert parse_json_object('```json\n{"a": 1}\n```') == {"a": 1}
    assert parse_json_object('Here you go: {"a": 1} hope it helps') == {"a": 1}
    for bad in ("", "nope", "[1, 2]", "{broken"):
        with pytest.raises(LLMError):
            parse_json_object(bad)


def test_gemini_schema_conversion():
    out = gemini_schema(SCHEMA)
    assert out["properties"]["items"]["items"]["properties"]["n"]["type"] == "NUMBER"
