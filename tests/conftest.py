from __future__ import annotations

import base64
import os
from collections.abc import AsyncIterator

import httpx
import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.state import AppState
from app.core.config import Settings
from app.core.kv import MemoryKV
from app.infrastructure.crypto.keys import LocalKeyProvider
from app.infrastructure.db.base import Base
from app.infrastructure.db.session import build_engine, build_sessionmaker
from app.main import create_app
from app.services.admin_auth import AdminAuthService, SessionManager

ADMIN_EMAIL = "admin@example.com"
ADMIN_PASSWORD = "Sup3rSecretPassw0rd"

# Default: SQLite in memory (fast). Set DV_TEST_DATABASE_URL to run against Postgres.
TEST_DB_URL = os.environ.get("DV_TEST_DATABASE_URL", "sqlite+aiosqlite:///:memory:")


def make_settings(**overrides) -> Settings:
    values = dict(
        env="test", database_url=TEST_DB_URL, redis_url="memory://",
        master_key=base64.b64encode(b"k" * 32).decode(),
        api_key_pepper="p" * 40, session_secret="s" * 40,
        rate_limit_api_per_minute=1000, rate_limit_login_per_minute=1000,
    )
    values.update(overrides)
    return Settings(_env_file=None, **values)


@pytest.fixture
def settings() -> Settings:
    return make_settings()


@pytest.fixture
async def state(settings: Settings) -> AsyncIterator[AppState]:
    engine = build_engine(settings.database_url)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.drop_all)
        await conn.run_sync(Base.metadata.create_all)
    kv = MemoryKV()
    st = AppState(settings=settings, engine=engine, sessionmaker=build_sessionmaker(engine),
                  kv=kv, keys=LocalKeyProvider(settings.master_key_bytes),
                  sessions=SessionManager(kv, settings))
    yield st
    await engine.dispose()


@pytest.fixture
async def db(state: AppState) -> AsyncIterator[AsyncSession]:
    async with state.sessionmaker() as session:
        yield session


@pytest.fixture
async def client(state: AppState) -> AsyncIterator[httpx.AsyncClient]:
    app = create_app(state.settings, state)
    app.state.dv = state
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as c:
        yield c


@pytest.fixture
async def admin_user(state: AppState):
    async with state.sessionmaker() as s:
        admin = await AdminAuthService(s, state.kv, state.settings).create_admin(
            ADMIN_EMAIL, ADMIN_PASSWORD)
        await s.commit()
        return admin


@pytest.fixture
async def admin_client(client: httpx.AsyncClient, admin_user) -> httpx.AsyncClient:
    r = await client.post("/api/v1/admin/auth/login",
                          json={"email": ADMIN_EMAIL, "password": ADMIN_PASSWORD})
    assert r.status_code == 200, r.text
    client.headers["X-CSRF-Token"] = r.json()["data"]["csrf_token"]
    return client


async def create_project(admin_client: httpx.AsyncClient, name: str = "Acme HR", **extra) -> dict:
    r = await admin_client.post("/api/v1/admin/projects", json={"name": name, **extra})
    assert r.status_code == 201, r.text
    return r.json()["data"]
