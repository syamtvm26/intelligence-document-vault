"""Admin users, login with lockout, and server-side sessions."""

from __future__ import annotations

import json
import secrets
from dataclasses import dataclass

from itsdangerous import BadSignature, URLSafeSerializer
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings
from app.core.errors import AppError, AuthenticationError, Conflict
from app.core.kv import KeyValueStore
from app.core.security import (
    hash_password,
    new_csrf_token,
    password_needs_rehash,
    validate_password_strength,
    verify_password,
)
from app.infrastructure.db.base import utcnow
from app.infrastructure.db.models import AdminUser
from app.infrastructure.db.repositories import AdminRepository
from app.services import audit
from app.services.audit import Actor

# Used to spend equal time when the email does not exist (avoids user enumeration by timing).
_DUMMY_HASH = hash_password("dummy-password-for-timing-1A")

SESSION_COOKIE = "dv_admin"


@dataclass
class AdminSession:
    sid: str
    admin_id: str
    email: str
    csrf_token: str


class SessionManager:
    def __init__(self, kv: KeyValueStore, settings: Settings) -> None:
        self.kv = kv
        self.ttl = settings.session_ttl_minutes * 60
        self.signer = URLSafeSerializer(settings.session_secret, salt="dv-admin-session")

    async def create(self, admin: AdminUser) -> tuple[str, AdminSession]:
        sid = secrets.token_urlsafe(32)
        session = AdminSession(sid=sid, admin_id=admin.id, email=admin.email,
                               csrf_token=new_csrf_token())
        await self.kv.set(f"sess:{sid}", json.dumps(session.__dict__), self.ttl)
        return self.signer.dumps(sid), session

    async def load(self, cookie: str | None) -> AdminSession | None:
        if not cookie:
            return None
        try:
            sid = self.signer.loads(cookie)
        except BadSignature:
            return None
        raw = await self.kv.get(f"sess:{sid}")
        if not raw:
            return None
        return AdminSession(**json.loads(raw))

    async def destroy(self, session: AdminSession) -> None:
        await self.kv.delete(f"sess:{session.sid}")


class AdminAuthService:
    def __init__(self, session: AsyncSession, kv: KeyValueStore, settings: Settings) -> None:
        self.s = session
        self.kv = kv
        self.settings = settings
        self.repo = AdminRepository(session)

    async def create_admin(self, email: str, password: str) -> AdminUser:
        email = email.strip().lower()
        if "@" not in email:
            raise AppError("Invalid email address", code="VALIDATION_ERROR", status_code=422)
        try:
            validate_password_strength(password)
        except ValueError as exc:
            raise AppError(str(exc), code="WEAK_PASSWORD", status_code=422) from exc
        if await self.repo.by_email(email):
            raise Conflict("An admin with this email already exists")
        admin = AdminUser(email=email, password_hash=hash_password(password))
        self.s.add(admin)
        await self.s.flush()
        await audit.record(self.s, Actor("system", None), "admin.created", target=admin.id)
        return admin

    async def authenticate(self, email: str, password: str, ip: str | None) -> AdminUser:
        email = email.strip().lower()
        lock_key = f"login-fail:{email}"
        failures = int(await self.kv.get(lock_key) or 0)
        if failures >= self.settings.login_max_failures:
            raise AuthenticationError(
                "Too many failed attempts. Try again later.", code="ACCOUNT_LOCKED")

        admin = await self.repo.by_email(email)
        ok = verify_password(admin.password_hash if admin else _DUMMY_HASH, password)
        if not admin or not ok or not admin.is_active:
            await self.kv.incr(lock_key, self.settings.login_lockout_minutes * 60)
            await audit.record(self.s, Actor("admin", admin.id if admin else None, ip),
                               "admin.login_failed", details={"email": email})
            raise AuthenticationError("Invalid email or password")

        await self.kv.delete(lock_key)
        if password_needs_rehash(admin.password_hash):
            admin.password_hash = hash_password(password)
        admin.last_login_at = utcnow()
        await audit.record(self.s, Actor("admin", admin.id, ip), "admin.login")
        return admin

    async def change_password(self, admin_id: str, current: str, new: str,
                              ip: str | None) -> None:
        admin = await self.repo.by_id(admin_id)
        if not admin or not verify_password(admin.password_hash, current):
            raise AuthenticationError("Current password is incorrect")
        try:
            validate_password_strength(new)
        except ValueError as exc:
            raise AppError(str(exc), code="WEAK_PASSWORD", status_code=422) from exc
        admin.password_hash = hash_password(new)
        await audit.record(self.s, Actor("admin", admin.id, ip), "admin.password_changed")
