from __future__ import annotations

from fastapi import APIRouter, Request, Response

from app.api.deps import AdminDep, DbDep, StateDep, client_ip
from app.api.envelope import ok
from app.api.schemas import AdminMe, ChangePasswordRequest, Envelope, LoginRequest
from app.core.ratelimit import enforce_rate_limit
from app.services.admin_auth import SESSION_COOKIE, AdminAuthService

router = APIRouter(prefix="/api/v1/admin/auth", tags=["admin: auth"])


def set_session_cookie(response: Response, state, cookie: str) -> None:
    response.set_cookie(SESSION_COOKIE, cookie, httponly=True, secure=state.settings.cookie_secure,
                        samesite="lax", max_age=state.settings.session_ttl_minutes * 60, path="/")


@router.post("/login", response_model=Envelope[AdminMe], summary="Admin login (sets session cookie)")
async def login(body: LoginRequest, request: Request, response: Response, state: StateDep,
                db: DbDep) -> dict:
    await enforce_rate_limit(state.kv, f"login:{client_ip(request)}",
                             state.settings.rate_limit_login_per_minute)
    admin = await AdminAuthService(db, state.kv, state.settings).authenticate(
        body.email, body.password, client_ip(request))
    cookie, session = await state.sessions.create(admin)
    set_session_cookie(response, state, cookie)
    return ok(AdminMe(id=admin.id, email=admin.email, csrf_token=session.csrf_token).model_dump())


@router.post("/logout", response_model=Envelope[dict], summary="End the admin session")
async def logout(admin: AdminDep, response: Response, state: StateDep) -> dict:
    await state.sessions.destroy(admin)
    response.delete_cookie(SESSION_COOKIE, path="/")
    return ok({"logged_out": True})


@router.get("/me", response_model=Envelope[AdminMe], summary="Current admin and CSRF token")
async def me(admin: AdminDep) -> dict:
    return ok(AdminMe(id=admin.admin_id, email=admin.email,
                      csrf_token=admin.csrf_token).model_dump())


@router.post("/change-password", response_model=Envelope[dict])
async def change_password(body: ChangePasswordRequest, request: Request, admin: AdminDep,
                          state: StateDep, db: DbDep) -> dict:
    await AdminAuthService(db, state.kv, state.settings).change_password(
        admin.admin_id, body.current_password, body.new_password, client_ip(request))
    return ok({"changed": True})
