"""Project management and API-key lifecycle."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any

from pydantic import ValidationError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings
from app.core.errors import AppError, AuthenticationError, Conflict, NotFound, PermissionDenied
from app.core.security import (
    constant_time_equals,
    generate_api_key,
    generate_hmac_secret,
    hash_api_key,
    parse_api_key_prefix,
)
from app.domain.enums import ApiKeyStatus, ProjectStatus
from app.domain.project_settings import ProjectSettings, validate_allowed_overrides
from app.infrastructure.crypto.keys import KeyProvider
from app.infrastructure.db.base import utcnow
from app.infrastructure.db.models import ApiKey, Project
from app.infrastructure.db.repositories import (
    ApiKeyRepository,
    LLMProviderRepository,
    ProjectRepository,
)
from app.services import audit
from app.services.audit import Actor


@dataclass
class IssuedCredentials:
    """Returned once at creation/rotation. Never persisted in plaintext."""

    key_id: str
    api_key: str
    hmac_secret: str | None = None


@dataclass
class ProjectContext:
    """The authenticated caller. All tenant-scoped work takes this, never a client-sent id."""

    project_id: str
    project_name: str
    key_id: str
    settings: ProjectSettings
    allowed_overrides: list[str] = field(default_factory=list)


def slugify(name: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")
    return slug[:60] or "project"


def _as_aware(dt: datetime | None) -> datetime | None:
    if dt is not None and dt.tzinfo is None:   # SQLite returns naive datetimes
        return dt.replace(tzinfo=UTC)
    return dt


class ProjectService:
    def __init__(self, session: AsyncSession, settings: Settings, keys: KeyProvider) -> None:
        self.s = session
        self.settings = settings
        self.keys = keys
        self.projects = ProjectRepository(session)
        self.api_keys = ApiKeyRepository(session)

    # ---------- projects ----------
    async def _validate_settings(self, raw: dict[str, Any]) -> dict[str, Any]:
        try:
            parsed = ProjectSettings.model_validate(raw)
        except ValidationError as exc:
            raise AppError("Invalid project settings", code="VALIDATION_ERROR", status_code=422,
                           details=exc.errors(include_url=False, include_input=False)) from exc
        if parsed.llm_provider_id:
            if not await LLMProviderRepository(self.s).get(parsed.llm_provider_id):
                raise AppError("llm_provider_id does not exist", code="VALIDATION_ERROR",
                               status_code=422)
        return parsed.model_dump(mode="json")

    @staticmethod
    def _validate_overrides(fields: list[str]) -> list[str]:
        try:
            return validate_allowed_overrides(fields)
        except ValueError as exc:
            raise AppError(str(exc), code="VALIDATION_ERROR", status_code=422) from exc

    async def create(self, actor: Actor, *, name: str, description: str | None = None,
                     settings: dict[str, Any] | None = None,
                     allowed_overrides: list[str] | None = None,
                     slug: str | None = None) -> tuple[Project, IssuedCredentials]:
        slug = slugify(slug or name)
        if await self.projects.by_slug(slug):
            raise Conflict(f"A project with slug '{slug}' already exists")
        project = Project(
            name=name.strip(), slug=slug, description=description,
            settings=await self._validate_settings(settings or {}),
            allowed_overrides=self._validate_overrides(allowed_overrides or []),
        )
        self.s.add(project)
        await self.s.flush()
        creds = await self._issue_key(project)
        await audit.record(self.s, actor, "project.created", project_id=project.id,
                           target=project.id, details={"name": project.name})
        return project, creds

    async def get(self, project_id: str) -> Project:
        project = await self.projects.get(project_id)
        if not project:
            raise NotFound("Project not found")
        return project

    async def update(self, actor: Actor, project_id: str, changes: dict[str, Any]) -> Project:
        project = await self.get(project_id)
        if "name" in changes and changes["name"]:
            project.name = changes["name"].strip()
        if "description" in changes:
            project.description = changes["description"]
        if "settings" in changes and changes["settings"] is not None:
            merged = {**project.settings, **changes["settings"]}
            project.settings = await self._validate_settings(merged)
        if "allowed_overrides" in changes and changes["allowed_overrides"] is not None:
            project.allowed_overrides = self._validate_overrides(changes["allowed_overrides"])
        if "status" in changes and changes["status"]:
            new_status = ProjectStatus(changes["status"])
            if project.status == ProjectStatus.REVOKED and new_status != ProjectStatus.REVOKED:
                raise Conflict("A revoked project cannot be reactivated")
            project.status = new_status
            if new_status == ProjectStatus.REVOKED:
                await self.api_keys.revoke_all(project.id, utcnow())
        project.updated_at = utcnow()
        await audit.record(self.s, actor, "project.updated", project_id=project.id,
                           target=project.id, details={"fields": sorted(changes)})
        return project

    # ---------- keys ----------
    async def _issue_key(self, project: Project, name: str = "default") -> IssuedCredentials:
        generated = generate_api_key(self.settings.api_key_pepper,
                                     "live" if self.settings.env == "production" else "test")
        hmac_secret = generate_hmac_secret()
        key = ApiKey(project_id=project.id, name=name, key_prefix=generated.prefix,
                     key_hash=generated.key_hash)
        self.s.add(key)
        await self.s.flush()
        key.hmac_secret_encrypted = self.keys.encrypt(hmac_secret, context=f"hmac:{key.id}")
        return IssuedCredentials(key_id=key.id, api_key=generated.plaintext,
                                 hmac_secret=hmac_secret)

    async def rotate_key(self, actor: Actor, project_id: str,
                         grace_hours: int | None = None) -> IssuedCredentials:
        project = await self.get(project_id)
        if project.status == ProjectStatus.REVOKED:
            raise Conflict("Cannot rotate keys of a revoked project")
        grace = self.settings.key_rotation_grace_hours if grace_hours is None else grace_hours
        now = utcnow()
        if grace > 0:
            await self.api_keys.mark_active_as_rotating(project.id, now + timedelta(hours=grace))
        else:
            await self.api_keys.revoke_all(project.id, now)
        creds = await self._issue_key(project)
        await audit.record(self.s, actor, "api_key.rotated", project_id=project.id,
                           target=creds.key_id, details={"grace_hours": grace})
        return creds

    async def revoke_key(self, actor: Actor, project_id: str, key_id: str | None = None) -> int:
        project = await self.get(project_id)
        now = utcnow()
        if key_id is None:
            count = await self.api_keys.revoke_all(project.id, now)
        else:
            key = await self.api_keys.get_for_project(project.id, key_id)
            if not key:
                raise NotFound("API key not found")
            if key.status == ApiKeyStatus.REVOKED:
                count = 0
            else:
                key.status, key.revoked_at, count = ApiKeyStatus.REVOKED, now, 1
        await audit.record(self.s, actor, "api_key.revoked", project_id=project.id,
                           target=key_id or "all", details={"count": count})
        return count

    async def list_keys(self, project_id: str) -> list[ApiKey]:
        await self.get(project_id)
        return list(await self.api_keys.for_project(project_id))

    # ---------- authentication ----------
    async def authenticate_key(self, plaintext: str | None) -> tuple[ProjectContext, ApiKey]:
        """Resolve a raw API key into a ProjectContext. Uniform 401 for any bad key."""
        invalid = AuthenticationError("Invalid or missing API key", code="INVALID_API_KEY")
        if not plaintext:
            raise invalid
        prefix = parse_api_key_prefix(plaintext.strip())
        if not prefix:
            raise invalid
        key = await self.api_keys.by_prefix(prefix)
        expected = key.key_hash if key else "0" * 64
        if not constant_time_equals(hash_api_key(plaintext.strip(), self.settings.api_key_pepper),
                                    expected) or key is None:
            raise invalid
        now = utcnow()
        if key.status == ApiKeyStatus.REVOKED:
            raise invalid
        expires = _as_aware(key.expires_at)
        if expires is not None and expires <= now:
            raise invalid
        project = await self.projects.get(key.project_id)
        if project is None or project.status == ProjectStatus.REVOKED:
            raise invalid
        if project.status == ProjectStatus.DISABLED:
            raise PermissionDenied("Project is disabled", code="PROJECT_DISABLED")
        key.last_used_at = now
        ctx = ProjectContext(
            project_id=project.id, project_name=project.name, key_id=key.id,
            settings=ProjectSettings.model_validate(project.settings),
            allowed_overrides=list(project.allowed_overrides or []),
        )
        return ctx, key

    def hmac_secret_for(self, key: ApiKey) -> str | None:
        if not key.hmac_secret_encrypted:
            return None
        return self.keys.decrypt(key.hmac_secret_encrypted, context=f"hmac:{key.id}")
