"""Process-wide services, created once at startup and stored on ``app.state``."""

from __future__ import annotations

from dataclasses import dataclass

import httpx
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from app.core.config import Settings
from app.core.kv import KeyValueStore
from app.infrastructure.crypto.keys import KeyProvider
from app.infrastructure.storage.local import LocalObjectStorage
from app.services.admin_auth import SessionManager
from app.services.queue import JobQueue
from app.services.text_extraction import OCREngine


@dataclass
class AppState:
    settings: Settings
    engine: AsyncEngine
    sessionmaker: async_sessionmaker[AsyncSession]
    kv: KeyValueStore
    keys: KeyProvider
    sessions: SessionManager
    storage: LocalObjectStorage | None = None
    ocr: OCREngine | None = None
    queue: JobQueue | None = None
    llm_transport: httpx.AsyncBaseTransport | None = None  # injectable for tests

    def processing(self):
        from app.services.processing import ProcessingService

        return ProcessingService(self.sessionmaker, self.settings, self.keys,
                                 self.storage, self.ocr,  # type: ignore[arg-type]
                                 llm_transport=self.llm_transport)
