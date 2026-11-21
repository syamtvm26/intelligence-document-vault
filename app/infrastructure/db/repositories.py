"""Data access. Tenant-owned queries always take a project id from the authenticated
context, never from client input."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime

from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.domain.enums import ApiKeyStatus
from app.infrastructure.db.models import AdminUser, ApiKey, AuditLog, LLMProviderConfig, Project


class AdminRepository:
    def __init__(self, session: AsyncSession) -> None:
        self.s = session

    async def by_email(self, email: str) -> AdminUser | None:
        return await self.s.scalar(select(AdminUser).where(AdminUser.email == email.lower()))

    async def by_id(self, admin_id: str) -> AdminUser | None:
        return await self.s.get(AdminUser, admin_id)

    async def count(self) -> int:
        return int(await self.s.scalar(select(func.count()).select_from(AdminUser)) or 0)


class ProjectRepository:
    def __init__(self, session: AsyncSession) -> None:
        self.s = session

    async def get(self, project_id: str) -> Project | None:
        return await self.s.get(Project, project_id)

    async def by_slug(self, slug: str) -> Project | None:
        return await self.s.scalar(select(Project).where(Project.slug == slug))

    async def list(self, *, limit: int, cursor: str | None) -> Sequence[Project]:
        q = select(Project).order_by(Project.id.desc()).limit(limit + 1)
        if cursor:
            q = q.where(Project.id < cursor)
        return (await self.s.scalars(q)).all()

    async def count(self) -> int:
        return int(await self.s.scalar(select(func.count()).select_from(Project)) or 0)


class ApiKeyRepository:
    def __init__(self, session: AsyncSession) -> None:
        self.s = session

    async def by_prefix(self, prefix: str) -> ApiKey | None:
        return await self.s.scalar(select(ApiKey).where(ApiKey.key_prefix == prefix))

    async def for_project(self, project_id: str) -> Sequence[ApiKey]:
        q = (select(ApiKey).where(ApiKey.project_id == project_id)
             .order_by(ApiKey.created_at.desc()))
        return (await self.s.scalars(q)).all()

    async def get_for_project(self, project_id: str, key_id: str) -> ApiKey | None:
        return await self.s.scalar(
            select(ApiKey).where(ApiKey.project_id == project_id, ApiKey.id == key_id)
        )

    async def mark_active_as_rotating(self, project_id: str, expires_at: datetime) -> int:
        result = await self.s.execute(
            update(ApiKey)
            .where(ApiKey.project_id == project_id, ApiKey.status == ApiKeyStatus.ACTIVE)
            .values(status=ApiKeyStatus.ROTATING, expires_at=expires_at)
        )
        return result.rowcount or 0

    async def revoke_all(self, project_id: str, now: datetime) -> int:
        result = await self.s.execute(
            update(ApiKey)
            .where(ApiKey.project_id == project_id, ApiKey.status != ApiKeyStatus.REVOKED)
            .values(status=ApiKeyStatus.REVOKED, revoked_at=now)
        )
        return result.rowcount or 0


class LLMProviderRepository:
    def __init__(self, session: AsyncSession) -> None:
        self.s = session

    async def list(self) -> Sequence[LLMProviderConfig]:
        return (await self.s.scalars(
            select(LLMProviderConfig).order_by(LLMProviderConfig.name))).all()

    async def get(self, provider_id: str) -> LLMProviderConfig | None:
        return await self.s.get(LLMProviderConfig, provider_id)

    async def by_name(self, name: str) -> LLMProviderConfig | None:
        return await self.s.scalar(select(LLMProviderConfig).where(LLMProviderConfig.name == name))

    async def default(self) -> LLMProviderConfig | None:
        return await self.s.scalar(select(LLMProviderConfig).where(
            LLMProviderConfig.is_default.is_(True), LLMProviderConfig.is_active.is_(True)))

    async def clear_default(self) -> None:
        await self.s.execute(update(LLMProviderConfig).values(is_default=False))


class AuditRepository:
    def __init__(self, session: AsyncSession) -> None:
        self.s = session

    async def recent(self, *, project_id: str | None = None, limit: int = 50) -> Sequence[AuditLog]:
        q = select(AuditLog).order_by(AuditLog.id.desc()).limit(limit)
        if project_id:
            q = q.where(AuditLog.project_id == project_id)
        return (await self.s.scalars(q)).all()
