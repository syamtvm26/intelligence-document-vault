"""LLM provider adapters. Phase 1 implements connection testing; ``complete_json`` lands in
Phase 3 together with the classification and extraction agents."""

from __future__ import annotations

import time
from dataclasses import dataclass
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

    async def complete_json(self, *, system: str, user: str, json_schema: dict[str, Any],
                            timeout: float) -> dict[str, Any]:
        raise NotImplementedError("Structured completion is implemented in Phase 3")


class AnthropicAdapter(BaseHTTPAdapter):
    models_path = "/v1/models"

    def headers(self) -> dict[str, str]:
        return {"x-api-key": self.conn.api_key or "", "anthropic-version": "2023-06-01"}


class OpenAIAdapter(BaseHTTPAdapter):
    def headers(self) -> dict[str, str]:
        return {"Authorization": f"Bearer {self.conn.api_key}"} if self.conn.api_key else {}


class GeminiAdapter(BaseHTTPAdapter):
    models_path = "/v1beta/models"

    def headers(self) -> dict[str, str]:
        return {"x-goog-api-key": self.conn.api_key or ""}

    def parse_models(self, payload: dict[str, Any]) -> list[str]:
        return [m.get("name", "").removeprefix("models/") for m in payload.get("models", [])]


class OllamaAdapter(BaseHTTPAdapter):
    models_path = "/api/tags"

    def parse_models(self, payload: dict[str, Any]) -> list[str]:
        return [m.get("name", "") for m in payload.get("models", [])]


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
