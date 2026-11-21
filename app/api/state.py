"""Process-wide services, created once at startup and stored on ``app.state``."""

from __future__ import annotations

from dataclasses import dataclass

import httpx
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from app.core.config import Settings
from app.core.kv import KeyValueStore
from app.infrastructure.crypto.keys import KeyProvider
from app.services.admin_auth import SessionManager


@dataclass
class AppState:
    settings: Settings
    engine: AsyncEngine
    sessionmaker: async_sessionmaker[AsyncSession]
    kv: KeyValueStore
    keys: KeyProvider
    sessions: SessionManager
    llm_transport: httpx.AsyncBaseTransport | None = None  # injectable for tests
