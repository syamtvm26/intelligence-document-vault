from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.logging import request_id_var
from app.infrastructure.db.models import AuditLog


@dataclass(frozen=True)
class Actor:
    type: str
    id: str | None
    ip: str | None = None


async def record(session: AsyncSession, actor: Actor, action: str, *, project_id: str | None = None,
                 target: str | None = None, details: dict[str, Any] | None = None) -> None:
    """Append an audit entry. ``details`` must never contain secrets or document content."""
    session.add(AuditLog(
        actor_type=actor.type, actor_id=actor.id, ip=actor.ip, action=action,
        project_id=project_id, target=target, details=details or {},
        request_id=request_id_var.get(),
    ))
