"""FastAPI dependencies: DB session, project API-key auth (+ optional HMAC), admin sessions."""

from __future__ import annotations

import time
from collections.abc import AsyncIterator
from typing import Annotated

from fastapi import Depends, Request
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.state import AppState
from app.core.errors import AuthenticationError, PermissionDenied
from app.core.ratelimit import enforce_rate_limit
from app.core.security import compute_signature, constant_time_equals, parse_api_key_prefix
from app.infrastructure.db.models import UsageCounter
from app.services.admin_auth import SESSION_COOKIE, AdminSession
from app.services.audit import Actor
from app.services.projects import ProjectContext, ProjectService

SAFE_METHODS = {"GET", "HEAD", "OPTIONS"}


def get_state(request: Request) -> AppState:
    return request.app.state.dv


StateDep = Annotated[AppState, Depends(get_state)]


async def get_db(state: StateDep) -> AsyncIterator[AsyncSession]:
    async with state.sessionmaker() as session:
        try:
            yield session
            await session.commit()
        except Exception:
            await session.rollback()
            raise


DbDep = Annotated[AsyncSession, Depends(get_db)]


def client_ip(request: Request) -> str | None:
    return request.client.host if request.client else None


async def _verify_hmac(request: Request, state: AppState, secret: str | None) -> None:
    ts = request.headers.get("X-Timestamp")
    nonce = request.headers.get("X-Nonce")
    sig = request.headers.get("X-Signature")
    if not (ts and nonce and sig and secret):
        raise AuthenticationError("HMAC signature required", code="SIGNATURE_REQUIRED")
    try:
        ts_int = int(ts)
    except ValueError as exc:
        raise AuthenticationError("Invalid X-Timestamp", code="INVALID_SIGNATURE") from exc
    skew = state.settings.hmac_max_skew_seconds
    if abs(time.time() - ts_int) > skew:
        raise AuthenticationError("Request timestamp outside allowed window",
                                  code="SIGNATURE_EXPIRED")
    if not (8 <= len(nonce) <= 128):
        raise AuthenticationError("Invalid X-Nonce", code="INVALID_SIGNATURE")
    path = request.url.path + (f"?{request.url.query}" if request.url.query else "")
    expected = compute_signature(secret, request.method, path, ts, nonce, await request.body())
    if not constant_time_equals(expected, sig.lower()):
        raise AuthenticationError("Invalid request signature", code="INVALID_SIGNATURE")
    if not await state.kv.set_if_absent(f"nonce:{nonce}", "1", skew * 2):
        raise AuthenticationError("Nonce already used", code="REPLAYED_REQUEST")


async def _count_usage(db: AsyncSession, project_id: str) -> None:
    period = time.strftime("%Y-%m", time.gmtime())
    row = await db.scalar(select(UsageCounter).where(
        UsageCounter.project_id == project_id, UsageCounter.period == period))
    if row is None:
        db.add(UsageCounter(project_id=project_id, period=period, api_calls=1))
    else:
        row.api_calls += 1


async def get_project_context(request: Request, state: StateDep, db: DbDep) -> ProjectContext:
    raw = request.headers.get("X-API-Key")
    prefix = parse_api_key_prefix(raw or "") or (client_ip(request) or "anon")
    await enforce_rate_limit(state.kv, f"api:{prefix}", state.settings.rate_limit_api_per_minute)
    service = ProjectService(db, state.settings, state.keys)
    ctx, key = await service.authenticate_key(raw)
    signed = request.headers.get("X-Signature") is not None
    if ctx.settings.require_hmac or signed:
        await _verify_hmac(request, state, service.hmac_secret_for(key))
    await _count_usage(db, ctx.project_id)
    request.state.project_id = ctx.project_id
    return ctx


ProjectDep = Annotated[ProjectContext, Depends(get_project_context)]


async def get_admin_session(request: Request, state: StateDep) -> AdminSession:
    if request.headers.get("X-API-Key"):
        # Project credentials can never act as an admin, even alongside a cookie.
        raise PermissionDenied("Project API keys cannot access admin endpoints")
    session = await state.sessions.load(request.cookies.get(SESSION_COOKIE))
    if session is None:
        raise AuthenticationError("Admin login required", code="ADMIN_LOGIN_REQUIRED")
    if request.method not in SAFE_METHODS:
        token = request.headers.get("X-CSRF-Token", "")
        if not constant_time_equals(token, session.csrf_token):
            raise PermissionDenied("Missing or invalid CSRF token", code="CSRF_FAILED")
    return session


AdminDep = Annotated[AdminSession, Depends(get_admin_session)]


def admin_actor(request: Request, admin: AdminSession) -> Actor:
    return Actor("admin", admin.admin_id, client_ip(request))
