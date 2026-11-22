"""LLM provider adapters: connection testing, model discovery and structured JSON completion.

Every adapter speaks its provider's HTTP API directly through httpx so a test transport can be
injected. ``complete_json`` asks the provider for output that matches a JSON schema, using the
provider's native structured-output feature where one exists, and always parses and returns a
plain ``dict``. Callers validate the content; adapters only guarantee "a JSON object came back".
"""

from __future__ import annotations

import asyncio
import json
import time
from dataclasses import dataclass, field
from typing import Any

import httpx

from app.domain.enums import LLMProviderType
from app.domain.ports import ProviderHealth

DEFAULT_BASE_URLS: dict[LLMProviderType, str | None] = {
    LLMProviderType.ANTHROPIC: "https://api.anthropic.com",
    LLMProviderType.OPENAI: "https://api.openai.com/v1",
    LLMProviderType.GEMINI: "https://generativelanguage.googleapis.com",
    LLMProviderType.OLLAMA: "http://host.docker.internal:11434",
    LLMProviderType.OPENAI_COMPATIBLE: None,  # must be supplied
}

# Offline hints shown before a live lookup. Provider catalogs change often, so the
# "Fetch available models" action (which calls the provider with your key) is authoritative.
SUGGESTED_MODELS: dict[LLMProviderType, list[str]] = {
    LLMProviderType.ANTHROPIC: ["claude-opus-5-5", "claude-sonnet-5-5", "claude-haiku-5-5"],
    LLMProviderType.OPENAI: ["gpt-4.1", "gpt-4.1-mini", "gpt-4o", "gpt-4o-mini"],
    LLMProviderType.GEMINI: ["gemini-2.5-pro", "gemini-2.5-flash"],
    LLMProviderType.OLLAMA: ["llama3.1", "qwen2.5", "mistral"],
    LLMProviderType.OPENAI_COMPATIBLE: [],
}

# Model families that cannot do chat/JSON completion; hidden from suggestions.
_NON_CHAT_MARKERS = ("embed", "tts", "whisper", "dall-e", "moderation", "transcribe", "audio",
                     "realtime", "image", "davinci", "babbage", "aqa", "imagen", "veo")


def chat_models_only(models: list[str]) -> list[str]:
    return sorted({m for m in models if m and not any(x in m.lower() for x in _NON_CHAT_MARKERS)})


REQUIRES_API_KEY: frozenset[LLMProviderType] = frozenset({
    LLMProviderType.ANTHROPIC, LLMProviderType.OPENAI, LLMProviderType.GEMINI,
})


@dataclass
class ProviderConnection:
    provider_type: LLMProviderType
    model: str
    base_url: str | None
    api_key: str | None
    params: dict[str, Any]
    timeout: float = 15.0


class LLMError(Exception):
    """A provider call failed. ``code`` is a stable error code shown to API clients."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


@dataclass
class JSONCompletion:
    data: dict[str, Any]
    model: str
    input_tokens: int = 0
    output_tokens: int = 0
    raw_text: str = field(default="", repr=False)

    @property
    def total_tokens(self) -> int:
        return self.input_tokens + self.output_tokens


def parse_json_object(text: str) -> dict[str, Any]:
    """Parse a JSON object, tolerating code fences or prose around it (some local models)."""
    text = (text or "").strip()
    if text.startswith("```"):
        text = text.strip("`")
        text = text[text.find("\n") + 1:] if "\n" in text else text
    try:
        value = json.loads(text)
    except json.JSONDecodeError:
        start, end = text.find("{"), text.rfind("}")
        if start < 0 or end <= start:
            raise LLMError("LLM_BAD_OUTPUT", "The model did not return JSON") from None
        try:
            value = json.loads(text[start:end + 1])
        except json.JSONDecodeError:
            raise LLMError("LLM_BAD_OUTPUT", "The model returned malformed JSON") from None
    if not isinstance(value, dict):
        raise LLMError("LLM_BAD_OUTPUT", "The model returned JSON that is not an object")
    return value


RETRY_STATUS = {429, 500, 502, 503, 504, 529}


class BaseHTTPAdapter:
    models_path: str = "/models"

    def __init__(self, conn: ProviderConnection,
                 transport: httpx.AsyncBaseTransport | None = None) -> None:
        self.conn = conn
        self.base_url = (conn.base_url or DEFAULT_BASE_URLS[conn.provider_type] or "").rstrip("/")
        self._transport = transport

    def headers(self) -> dict[str, str]:
        return {}

    def parse_models(self, payload: dict[str, Any]) -> list[str]:
        return [m.get("id", "") for m in payload.get("data", [])]

    async def health_check(self) -> ProviderHealth:
        start = time.perf_counter()
        try:
            async with httpx.AsyncClient(timeout=self.conn.timeout,
                                         transport=self._transport) as client:
                resp = await client.get(self.base_url + self.models_path, headers=self.headers())
        except httpx.HTTPError as exc:
            return ProviderHealth(False, self._ms(start), f"Connection failed: {type(exc).__name__}")
        ms = self._ms(start)
        if resp.status_code in (401, 403):
            return ProviderHealth(False, ms, "Authentication failed: check the API key")
        if resp.status_code >= 400:
            return ProviderHealth(False, ms, f"Provider returned HTTP {resp.status_code}")
        try:
            models = [m for m in self.parse_models(resp.json()) if m]
        except ValueError:
            return ProviderHealth(False, ms, "Provider returned an unexpected response")
        chat = chat_models_only(models) or sorted(models)
        if self.conn.model and models and not any(self._matches(self.conn.model, m)
                                                  for m in models):
            close = [m for m in chat if self.conn.model.lower().split("-")[0] in m.lower()][:5]
            hint = ", ".join(close or chat[:5])
            return ProviderHealth(True, ms, f"Connected, but model '{self.conn.model}' was not "
                                  f"found. Try one of: {hint}", chat[:200])
        return ProviderHealth(True, ms, "Connected", chat[:200])

    @staticmethod
    def _matches(wanted: str, listed: str) -> bool:
        return listed == wanted or listed.endswith("/" + wanted) or listed.startswith(wanted + ":")

    @staticmethod
    def _ms(start: float) -> int:
        return int((time.perf_counter() - start) * 1000)

    # ---------- structured completion ----------
    @property
    def max_tokens(self) -> int:
        return int(self.conn.params.get("max_tokens") or 8192)

    async def _post(self, path: str, body: dict[str, Any], timeout: float,
                    headers: dict[str, str] | None = None) -> httpx.Response:
        """POST with one retry on rate limits, overload and 5xx. Maps failures to LLMError."""
        url = self.base_url + path
        for attempt in (1, 2):
            try:
                async with httpx.AsyncClient(timeout=timeout, transport=self._transport) as client:
                    resp = await client.post(url, json=body, headers={**self.headers(),
                                                                      **(headers or {})})
            except httpx.TimeoutException:
                raise LLMError("LLM_TIMEOUT", "The LLM provider did not answer in time") from None
            except httpx.HTTPError as exc:
                raise LLMError("LLM_PROVIDER_ERROR",
                               f"Could not reach the LLM provider ({type(exc).__name__})") from None
            if resp.status_code in RETRY_STATUS and attempt == 1:
                await asyncio.sleep(min(float(resp.headers.get("retry-after") or 1), 5))
                continue
            break
        if resp.status_code in (401, 403):
            raise LLMError("LLM_AUTH_FAILED", "The LLM provider rejected the API key")
        if resp.status_code == 429:
            raise LLMError("LLM_RATE_LIMITED", "The LLM provider is rate limiting requests")
        if resp.status_code >= 400:
            raise LLMError("LLM_PROVIDER_ERROR",
                           f"The LLM provider returned HTTP {resp.status_code}: "
                           f"{_error_detail(resp)}")
        return resp

    async def complete_json(self, *, system: str, user: str, json_schema: dict[str, Any],
                            timeout: float, schema_name: str = "result") -> JSONCompletion:
        raise NotImplementedError


def _error_detail(resp: httpx.Response) -> str:
    try:
        body = resp.json()
    except ValueError:
        return resp.text[:200]
    err = body.get("error") if isinstance(body, dict) else None
    if isinstance(err, dict):
        return str(err.get("message") or err.get("type") or "")[:200]
    return str(err or body)[:200]


def _json(resp: httpx.Response) -> dict[str, Any]:
    try:
        payload = resp.json()
    except ValueError:
        raise LLMError("LLM_PROVIDER_ERROR", "The LLM provider returned a non-JSON body") from None
    if not isinstance(payload, dict):
        raise LLMError("LLM_PROVIDER_ERROR", "Unexpected response from the LLM provider")
    return payload


def gemini_schema(schema: dict[str, Any]) -> dict[str, Any]:
    """Gemini's responseSchema is an OpenAPI subset: upper-case types, no additionalProperties."""
    out: dict[str, Any] = {}
    for key, value in schema.items():
        if key == "additionalProperties":
            continue
        if key == "type" and isinstance(value, str):
            out[key] = value.upper()
        elif key == "properties" and isinstance(value, dict):
            out[key] = {k: gemini_schema(v) for k, v in value.items()}
        elif key == "items" and isinstance(value, dict):
            out[key] = gemini_schema(value)
        else:
            out[key] = value
    return out


class AnthropicAdapter(BaseHTTPAdapter):
    """Claude Messages API with structured outputs (``output_config.format``).

    Sampling parameters (temperature, top_p) are not sent: current Claude models reject them.
    """

    models_path = "/v1/models"

    def headers(self) -> dict[str, str]:
        return {"x-api-key": self.conn.api_key or "", "anthropic-version": "2023-06-01"}

    async def complete_json(self, *, system: str, user: str, json_schema: dict[str, Any],
                            timeout: float, schema_name: str = "result") -> JSONCompletion:
        body = {
            "model": self.conn.model, "max_tokens": self.max_tokens, "system": system,
            "messages": [{"role": "user", "content": user}],
            "output_config": {"format": {"type": "json_schema", "schema": json_schema}},
        }
        payload = _json(await self._post("/v1/messages", body, timeout))
        stop = payload.get("stop_reason")
        if stop == "refusal":
            raise LLMError("LLM_REFUSED", "The model declined to process this document")
        if stop == "max_tokens":
            raise LLMError("LLM_BAD_OUTPUT", "The model ran out of output tokens; "
                                             "raise max_tokens for this provider")
        text = "".join(b.get("text", "") for b in payload.get("content") or []
                       if isinstance(b, dict) and b.get("type") == "text")
        usage = payload.get("usage") or {}
        return JSONCompletion(parse_json_object(text), payload.get("model") or self.conn.model,
                              int(usage.get("input_tokens") or 0),
                              int(usage.get("output_tokens") or 0), text)


class OpenAIAdapter(BaseHTTPAdapter):
    """OpenAI Chat Completions with strict JSON schema. OpenAI-compatible servers that do not
    support ``json_schema`` get one retry with ``json_object`` and the schema in the prompt."""

    def headers(self) -> dict[str, str]:
        return {"Authorization": f"Bearer {self.conn.api_key}"} if self.conn.api_key else {}

    def _body(self, system: str, user: str, response_format: dict[str, Any]) -> dict[str, Any]:
        body: dict[str, Any] = {
            "model": self.conn.model, "response_format": response_format,
            "messages": [{"role": "system", "content": system},
                         {"role": "user", "content": user}],
            "max_completion_tokens" if self.conn.provider_type == LLMProviderType.OPENAI
            else "max_tokens": self.max_tokens,
        }
        for key in ("temperature", "top_p"):
            if self.conn.params.get(key) is not None:
                body[key] = self.conn.params[key]
        return body

    async def complete_json(self, *, system: str, user: str, json_schema: dict[str, Any],
                            timeout: float, schema_name: str = "result") -> JSONCompletion:
        strict = {"type": "json_schema",
                  "json_schema": {"name": schema_name, "schema": json_schema, "strict": True}}
        try:
            resp = await self._post("/chat/completions", self._body(system, user, strict), timeout)
        except LLMError as exc:
            if self.conn.provider_type != LLMProviderType.OPENAI_COMPATIBLE or \
                    "HTTP 400" not in exc.message:
                raise
            hint = ("\n\nRespond with a single JSON object matching this JSON schema:\n"
                    + json.dumps(json_schema))
            resp = await self._post("/chat/completions",
                                    self._body(system + hint, user, {"type": "json_object"}),
                                    timeout)
        payload = _json(resp)
        choices = payload.get("choices") or [{}]
        message = choices[0].get("message") or {}
        if message.get("refusal"):
            raise LLMError("LLM_REFUSED", "The model declined to process this document")
        if choices[0].get("finish_reason") == "length":
            raise LLMError("LLM_BAD_OUTPUT", "The model ran out of output tokens; "
                                             "raise max_tokens for this provider")
        text = message.get("content") or ""
        usage = payload.get("usage") or {}
        return JSONCompletion(parse_json_object(text), payload.get("model") or self.conn.model,
                              int(usage.get("prompt_tokens") or 0),
                              int(usage.get("completion_tokens") or 0), text)


class GeminiAdapter(BaseHTTPAdapter):
    models_path = "/v1beta/models"

    def headers(self) -> dict[str, str]:
        return {"x-goog-api-key": self.conn.api_key or ""}

    def parse_models(self, payload: dict[str, Any]) -> list[str]:
        return [m.get("name", "").removeprefix("models/") for m in payload.get("models", [])]

    async def complete_json(self, *, system: str, user: str, json_schema: dict[str, Any],
                            timeout: float, schema_name: str = "result") -> JSONCompletion:
        config: dict[str, Any] = {"responseMimeType": "application/json",
                                  "responseSchema": gemini_schema(json_schema),
                                  "maxOutputTokens": self.max_tokens}
        if self.conn.params.get("temperature") is not None:
            config["temperature"] = self.conn.params["temperature"]
        body = {"systemInstruction": {"parts": [{"text": system}]},
                "contents": [{"role": "user", "parts": [{"text": user}]}],
                "generationConfig": config}
        model = self.conn.model.removeprefix("models/")
        payload = _json(await self._post(f"/v1beta/models/{model}:generateContent", body, timeout))
        candidates = payload.get("candidates") or []
        if not candidates:
            reason = (payload.get("promptFeedback") or {}).get("blockReason")
            raise LLMError("LLM_REFUSED" if reason else "LLM_BAD_OUTPUT",
                           f"The model returned no answer{f' ({reason})' if reason else ''}")
        cand = candidates[0]
        if cand.get("finishReason") in ("SAFETY", "RECITATION", "PROHIBITED_CONTENT"):
            raise LLMError("LLM_REFUSED", "The model declined to process this document")
        text = "".join(p.get("text", "") for p in (cand.get("content") or {}).get("parts") or [])
        usage = payload.get("usageMetadata") or {}
        return JSONCompletion(parse_json_object(text), payload.get("modelVersion") or model,
                              int(usage.get("promptTokenCount") or 0),
                              int(usage.get("candidatesTokenCount") or 0), text)


class OllamaAdapter(BaseHTTPAdapter):
    models_path = "/api/tags"

    def parse_models(self, payload: dict[str, Any]) -> list[str]:
        return [m.get("name", "") for m in payload.get("models", [])]

    async def complete_json(self, *, system: str, user: str, json_schema: dict[str, Any],
                            timeout: float, schema_name: str = "result") -> JSONCompletion:
        options: dict[str, Any] = {"num_predict": self.max_tokens,
                                   "temperature": self.conn.params.get("temperature", 0)}
        body = {"model": self.conn.model, "stream": False, "format": json_schema,
                "options": options,
                "messages": [{"role": "system", "content": system},
                             {"role": "user", "content": user}]}
        payload = _json(await self._post("/api/chat", body, timeout))
        text = (payload.get("message") or {}).get("content") or ""
        return JSONCompletion(parse_json_object(text), payload.get("model") or self.conn.model,
                              int(payload.get("prompt_eval_count") or 0),
                              int(payload.get("eval_count") or 0), text)


ADAPTERS: dict[LLMProviderType, type[BaseHTTPAdapter]] = {
    LLMProviderType.ANTHROPIC: AnthropicAdapter,
    LLMProviderType.OPENAI: OpenAIAdapter,
    LLMProviderType.GEMINI: GeminiAdapter,
    LLMProviderType.OLLAMA: OllamaAdapter,
    LLMProviderType.OPENAI_COMPATIBLE: OpenAIAdapter,
}


def build_adapter(conn: ProviderConnection,
                  transport: httpx.AsyncBaseTransport | None = None) -> BaseHTTPAdapter:
    return ADAPTERS[conn.provider_type](conn, transport=transport)
