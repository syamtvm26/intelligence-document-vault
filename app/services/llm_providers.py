"""Admin-managed LLM provider configurations. API keys are encrypted at rest and never
returned after they are saved (only the last 4 characters are shown)."""

from __future__ import annotations

from typing import Any
from urllib.parse import urlparse

import httpx
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings
from app.core.errors import AppError, Conflict, NotFound
from app.domain.enums import LLMProviderType
from app.domain.ports import ProviderHealth
from app.infrastructure.crypto.keys import KeyProvider
from app.infrastructure.db.base import utcnow
from app.infrastructure.db.models import LLMProviderConfig, Project
from app.infrastructure.db.repositories import LLMProviderRepository
from app.infrastructure.providers.llm.adapters import (
    DEFAULT_BASE_URLS,
    REQUIRES_API_KEY,
    SUGGESTED_MODELS,
    ProviderConnection,
    build_adapter,
)
from app.services import audit
from app.services.audit import Actor

ALLOWED_PARAMS = {"temperature", "max_tokens", "timeout_seconds", "top_p"}


def _validate_base_url(url: str | None) -> str | None:
    if not url:
        return None
    parsed = urlparse(url)
    if parsed.scheme not in ("http", "https") or not parsed.netloc or parsed.username:
        raise AppError("base_url must be an http(s) URL without credentials",
                       code="VALIDATION_ERROR", status_code=422)
    return url.rstrip("/")


def _validate_params(params: dict[str, Any] | None) -> dict[str, Any]:
    params = params or {}
    unknown = set(params) - ALLOWED_PARAMS
    if unknown:
        raise AppError(f"Unsupported params: {', '.join(sorted(unknown))}",
                       code="VALIDATION_ERROR", status_code=422)
    return params


class LLMProviderService:
    def __init__(self, session: AsyncSession, settings: Settings, keys: KeyProvider,
                 transport: httpx.AsyncBaseTransport | None = None) -> None:
        self.s = session
        self.settings = settings
        self.keys = keys
        self.repo = LLMProviderRepository(session)
        self.transport = transport

    def _encrypt(self, provider_id: str, api_key: str) -> str:
        return self.keys.encrypt(api_key, context=f"llm:{provider_id}")

    def decrypt_key(self, provider: LLMProviderConfig) -> str | None:
        if not provider.api_key_encrypted:
            return None
        return self.keys.decrypt(provider.api_key_encrypted, context=f"llm:{provider.id}")

    async def get(self, provider_id: str) -> LLMProviderConfig:
        provider = await self.repo.get(provider_id)
        if not provider:
            raise NotFound("LLM provider not found")
        return provider

    async def create(self, actor: Actor, *, name: str, provider_type: str, model: str,
                     base_url: str | None = None, api_key: str | None = None,
                     params: dict[str, Any] | None = None,
                     is_default: bool = False) -> LLMProviderConfig:
        ptype = LLMProviderType(provider_type)
        if await self.repo.by_name(name.strip()):
            raise Conflict("A provider with this name already exists")
        base_url = _validate_base_url(base_url)
        if ptype == LLMProviderType.OPENAI_COMPATIBLE and not base_url:
            raise AppError("base_url is required for OpenAI-compatible providers",
                           code="VALIDATION_ERROR", status_code=422)
        if ptype in REQUIRES_API_KEY and not api_key:
            raise AppError(f"api_key is required for {ptype.value}", code="VALIDATION_ERROR",
                           status_code=422)
        provider = LLMProviderConfig(name=name.strip(), provider_type=ptype, model=model.strip(),
                                     base_url=base_url, params=_validate_params(params))
        self.s.add(provider)
        await self.s.flush()
        if api_key:
            provider.api_key_encrypted = self._encrypt(provider.id, api_key)
            provider.api_key_last4 = api_key[-4:]
        if is_default or await self.repo.default() is None:
            await self._make_default(provider)
        await audit.record(self.s, actor, "llm_provider.created", target=provider.id,
                           details={"type": ptype.value, "model": provider.model})
        return provider

    async def update(self, actor: Actor, provider_id: str,
                     changes: dict[str, Any]) -> LLMProviderConfig:
        provider = await self.get(provider_id)
        if changes.get("name"):
            other = await self.repo.by_name(changes["name"].strip())
            if other and other.id != provider.id:
                raise Conflict("A provider with this name already exists")
            provider.name = changes["name"].strip()
        if changes.get("model"):
            provider.model = changes["model"].strip()
        if "base_url" in changes:
            provider.base_url = _validate_base_url(changes["base_url"])
        if changes.get("params") is not None:
            provider.params = _validate_params(changes["params"])
        if changes.get("api_key"):
            provider.api_key_encrypted = self._encrypt(provider.id, changes["api_key"])
            provider.api_key_last4 = changes["api_key"][-4:]
            provider.last_test_ok = None
        if "is_active" in changes and changes["is_active"] is not None:
            provider.is_active = bool(changes["is_active"])
            if not provider.is_active:
                provider.is_default = False
        if changes.get("is_default"):
            await self._make_default(provider)
        provider.updated_at = utcnow()
        await audit.record(self.s, actor, "llm_provider.updated", target=provider.id,
                           details={"fields": sorted(k for k in changes if k != "api_key")
                                    + (["api_key"] if changes.get("api_key") else [])})
        return provider

    async def delete(self, actor: Actor, provider_id: str) -> None:
        provider = await self.get(provider_id)
        from sqlalchemy import select

        projects = (await self.s.scalars(select(Project))).all()
        in_use = [p.slug for p in projects if (p.settings or {}).get("llm_provider_id")
                  == provider.id]
        if in_use:
            raise Conflict(f"Provider is used by projects: {', '.join(in_use)}")
        await self.s.delete(provider)
        await audit.record(self.s, actor, "llm_provider.deleted", target=provider_id)

    async def _make_default(self, provider: LLMProviderConfig) -> None:
        if not provider.is_active:
            raise AppError("An inactive provider cannot be the default", code="VALIDATION_ERROR",
                           status_code=422)
        await self.repo.clear_default()
        provider.is_default = True

    async def test(self, actor: Actor, provider_id: str) -> ProviderHealth:
        provider = await self.get(provider_id)
        conn = ProviderConnection(
            provider_type=LLMProviderType(provider.provider_type), model=provider.model,
            base_url=provider.base_url or DEFAULT_BASE_URLS[LLMProviderType(
                provider.provider_type)],
            api_key=self.decrypt_key(provider), params=provider.params or {},
            timeout=self.settings.llm_test_timeout_seconds,
        )
        result = await build_adapter(conn, transport=self.transport).health_check()
        provider.last_test_ok = result.ok
        provider.last_tested_at = utcnow()
        await audit.record(self.s, actor, "llm_provider.tested", target=provider.id,
                           details={"ok": result.ok})
        return result

    async def discover_models(self, *, provider_type: str, base_url: str | None = None,
                              api_key: str | None = None,
                              provider_id: str | None = None) -> dict[str, Any]:
        """List models the provider offers for these credentials, without saving anything.

        Falls back to the stored key when editing a saved provider and no new key is typed.
        Always returns the offline suggestions too, so the form has something to offer.
        """
        try:
            ptype = LLMProviderType(provider_type)
        except ValueError as exc:
            raise AppError("Unknown provider type", code="VALIDATION_ERROR",
                           status_code=422) from exc
        suggested = list(SUGGESTED_MODELS[ptype])
        base_url = _validate_base_url(base_url)
        if not api_key and provider_id:
            api_key = self.decrypt_key(await self.get(provider_id))
        if ptype == LLMProviderType.OPENAI_COMPATIBLE and not base_url:
            return {"live": False, "models": [], "suggested": suggested,
                    "detail": "Enter the base URL to look up models."}
        if ptype in REQUIRES_API_KEY and not api_key:
            return {"live": False, "models": [], "suggested": suggested,
                    "detail": "Enter the API key to load the models your account can use. "
                              "Showing common suggestions for now."}
        conn = ProviderConnection(provider_type=ptype, model="", api_key=api_key, params={},
                                  base_url=base_url or DEFAULT_BASE_URLS[ptype],
                                  timeout=self.settings.llm_test_timeout_seconds)
        result = await build_adapter(conn, transport=self.transport).health_check()
        if not result.ok:
            return {"live": False, "models": [], "suggested": suggested,
                    "detail": f"{result.detail}. Showing common suggestions instead."}
        models = result.models or []
        return {"live": True, "models": models, "suggested": suggested,
                "detail": f"Found {len(models)} models for this account."}

    async def resolve_for_project(self, project_settings: dict[str, Any]) -> LLMProviderConfig | None:
        """Project override first, else platform default. Used by Phase 3 agents."""
        pid = (project_settings or {}).get("llm_provider_id")
        if pid:
            provider = await self.repo.get(pid)
            if provider and provider.is_active:
                return provider
        return await self.repo.default()
