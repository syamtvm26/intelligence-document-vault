"""Server-rendered admin dashboard (Jinja2 + HTMX + Bootstrap).

Calls the same services as the admin JSON API. Every POST form carries a CSRF token.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from fastapi import APIRouter, Depends, Form, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from fastapi.templating import Jinja2Templates
from sqlalchemy import func, select

from app.api.deps import DbDep, StateDep, client_ip
from app.api.v1.admin_auth import set_session_cookie
from app.core.errors import AppError, AuthenticationError, PermissionDenied
from app.core.ratelimit import enforce_rate_limit
from app.core.security import constant_time_equals
from app.domain.enums import LLMProviderType, ProjectStatus
from app.domain.project_settings import OVERRIDABLE_FIELDS, ProjectSettings
from app.infrastructure.db.models import ApiKey, LLMProviderConfig, Project, UsageCounter
from app.infrastructure.db.repositories import (
    AuditRepository,
    LLMProviderRepository,
    ProjectRepository,
)
from app.infrastructure.providers.llm.adapters import DEFAULT_BASE_URLS, SUGGESTED_MODELS
from app.services.admin_auth import SESSION_COOKIE, AdminAuthService, AdminSession
from app.services.audit import Actor
from app.services.llm_providers import LLMProviderService
from app.services.projects import ProjectService

templates = Jinja2Templates(directory=str(Path(__file__).parent / "templates"))
router = APIRouter(prefix="/admin", include_in_schema=False)

BOOL_SETTINGS = ["store_original", "store_text", "store_extraction", "enable_ocr",
                 "enable_classification", "enable_extraction", "enable_vector_index",
                 "encrypt_at_rest", "require_hmac"]
BOOL_LABELS = {
    "store_original": "Store original PDF", "store_text": "Store extracted text",
    "store_extraction": "Store structured extraction", "enable_ocr": "Enable OCR",
    "enable_classification": "Enable classification", "enable_extraction": "Enable extraction",
    "enable_vector_index": "Enable vector indexing", "encrypt_at_rest": "Encrypt at rest",
    "require_hmac": "Require HMAC signing",
}


class LoginRedirect(Exception):
    pass


async def dashboard_session(request: Request, state: StateDep) -> AdminSession:
    session = await state.sessions.load(request.cookies.get(SESSION_COOKIE))
    if session is None:
        raise AuthenticationError("Admin login required")
    return session


async def check_csrf(request: Request, session: AdminSession) -> None:
    form = await request.form()
    token = str(form.get("csrf_token") or request.headers.get("X-CSRF-Token") or "")
    if not constant_time_equals(token, session.csrf_token):
        raise PermissionDenied("Invalid CSRF token", code="CSRF_FAILED")


def render(request: Request, name: str, ctx: dict[str, Any], status_code: int = 200) -> HTMLResponse:
    return templates.TemplateResponse(request, name, ctx, status_code=status_code)


def actor(request: Request, s: AdminSession) -> Actor:
    return Actor("admin", s.admin_id, client_ip(request))


def back(url: str, msg: str | None = None) -> RedirectResponse:
    from urllib.parse import quote

    return RedirectResponse(url + (f"?msg={quote(msg)}" if msg else ""), status_code=303)


# ---------------- auth ----------------
@router.get("/login", response_class=HTMLResponse)
async def login_page(request: Request) -> HTMLResponse:
    return render(request, "login.html", {"error": None})


@router.post("/login")
async def login_submit(request: Request, state: StateDep, db: DbDep,
                       email: str = Form(...), password: str = Form(...)) -> Response:
    try:
        await enforce_rate_limit(state.kv, f"login:{client_ip(request)}",
                                 state.settings.rate_limit_login_per_minute)
        admin = await AdminAuthService(db, state.kv, state.settings).authenticate(
            email, password, client_ip(request))
    except AppError as exc:
        await db.commit()  # keep the failed-login audit entry
        return render(request, "login.html", {"error": exc.message}, status_code=exc.status_code)
    cookie, _ = await state.sessions.create(admin)
    response = RedirectResponse("/admin", status_code=303)
    set_session_cookie(response, state, cookie)
    return response


@router.post("/logout")
async def logout(request: Request, state: StateDep,
                 s: AdminSession = Depends(dashboard_session)) -> Response:
    await check_csrf(request, s)
    await state.sessions.destroy(s)
    response = RedirectResponse("/admin/login", status_code=303)
    response.delete_cookie(SESSION_COOKIE, path="/")
    return response


@router.get("/account", response_class=HTMLResponse)
async def account(request: Request, s: AdminSession = Depends(dashboard_session)) -> HTMLResponse:
    return render(request, "account.html", {"s": s, "error": None,
                                            "msg": request.query_params.get("msg")})


@router.post("/account")
async def account_submit(request: Request, state: StateDep, db: DbDep,
                         s: AdminSession = Depends(dashboard_session),
                         current_password: str = Form(...), new_password: str = Form(...)
                         ) -> Response:
    await check_csrf(request, s)
    try:
        await AdminAuthService(db, state.kv, state.settings).change_password(
            s.admin_id, current_password, new_password, client_ip(request))
    except AppError as exc:
        return render(request, "account.html", {"s": s, "error": exc.message, "msg": None}, 422)
    return back("/admin/account", "Password changed")


# ---------------- overview ----------------
@router.get("", response_class=HTMLResponse)
async def overview(request: Request, db: DbDep,
                   s: AdminSession = Depends(dashboard_session)) -> HTMLResponse:
    stats = {
        "projects": await ProjectRepository(db).count(),
        "active_projects": await db.scalar(select(func.count()).select_from(Project).where(
            Project.status == ProjectStatus.ACTIVE)) or 0,
        "active_keys": await db.scalar(select(func.count()).select_from(ApiKey).where(
            ApiKey.status != "revoked")) or 0,
        "providers": await db.scalar(select(func.count()).select_from(LLMProviderConfig)) or 0,
        "api_calls": await db.scalar(select(func.coalesce(func.sum(UsageCounter.api_calls), 0)))
        or 0,
    }
    default = await LLMProviderRepository(db).default()
    recent = await AuditRepository(db).recent(limit=10)
    return render(request, "overview.html", {"s": s, "stats": stats, "default_provider": default,
                                             "recent": recent})


# ---------------- projects ----------------
@router.get("/projects", response_class=HTMLResponse)
async def projects_list(request: Request, db: DbDep,
                        s: AdminSession = Depends(dashboard_session)) -> HTMLResponse:
    projects = await ProjectRepository(db).list(limit=500, cursor=None)
    return render(request, "projects/list.html", {"s": s, "projects": projects,
                                                  "msg": request.query_params.get("msg")})


@router.get("/projects/new", response_class=HTMLResponse)
async def project_new(request: Request, s: AdminSession = Depends(dashboard_session)
                      ) -> HTMLResponse:
    return render(request, "projects/new.html", {"s": s, "error": None})


@router.post("/projects/new")
async def project_create(request: Request, state: StateDep, db: DbDep,
                         s: AdminSession = Depends(dashboard_session),
                         name: str = Form(...), description: str = Form("")) -> Response:
    await check_csrf(request, s)
    try:
        project, creds = await ProjectService(db, state.settings, state.keys).create(
            actor(request, s), name=name, description=description or None)
    except AppError as exc:
        return render(request, "projects/new.html", {"s": s, "error": exc.message}, 422)
    return render(request, "projects/credentials.html",
                  {"s": s, "project": project, "creds": creds, "rotated": False})


async def _project_page(request: Request, db, state, s, project_id: str,
                        error: str | None = None, status_code: int = 200) -> HTMLResponse:
    svc = ProjectService(db, state.settings, state.keys)
    project = await svc.get(project_id)
    return render(request, "projects/detail.html", {
        "s": s, "project": project, "keys": await svc.list_keys(project_id),
        "settings": ProjectSettings.model_validate(project.settings),
        "bool_settings": BOOL_SETTINGS, "bool_labels": BOOL_LABELS,
        "overridable": sorted(OVERRIDABLE_FIELDS),
        "providers": await LLMProviderRepository(db).list(), "error": error,
        "msg": request.query_params.get("msg"),
        "audit": await AuditRepository(db).recent(project_id=project_id, limit=15),
    }, status_code=status_code)


@router.get("/projects/{project_id}", response_class=HTMLResponse)
async def project_detail(project_id: str, request: Request, state: StateDep, db: DbDep,
                         s: AdminSession = Depends(dashboard_session)) -> HTMLResponse:
    return await _project_page(request, db, state, s, project_id)


@router.post("/projects/{project_id}/settings")
async def project_settings(project_id: str, request: Request, state: StateDep, db: DbDep,
                           s: AdminSession = Depends(dashboard_session)) -> Response:
    await check_csrf(request, s)
    form = await request.form()
    settings: dict[str, Any] = {k: (form.get(k) == "on") for k in BOOL_SETTINGS}
    for k in ("max_file_mb", "max_pages"):
        settings[k] = form.get(k)
    settings["retention_days"] = form.get("retention_days") or None
    settings["classification_min_confidence"] = form.get("classification_min_confidence")
    settings["extraction_mode"] = form.get("extraction_mode")
    settings["llm_provider_id"] = form.get("llm_provider_id") or None
    changes = {"name": form.get("name"), "description": form.get("description") or None,
               "settings": settings,
               "allowed_overrides": [str(v) for v in form.getlist("allowed_overrides")]}
    try:
        await ProjectService(db, state.settings, state.keys).update(actor(request, s), project_id,
                                                                    changes)
    except AppError as exc:
        await db.rollback()
        return await _project_page(request, db, state, s, project_id, exc.message, 422)
    return back(f"/admin/projects/{project_id}", "Settings saved")


@router.post("/projects/{project_id}/status")
async def project_status(project_id: str, request: Request, state: StateDep, db: DbDep,
                         s: AdminSession = Depends(dashboard_session),
                         status: str = Form(...)) -> Response:
    await check_csrf(request, s)
    try:
        await ProjectService(db, state.settings, state.keys).update(
            actor(request, s), project_id, {"status": status})
    except (AppError, ValueError) as exc:
        await db.rollback()
        return await _project_page(request, db, state, s, project_id, str(exc), 422)
    return back(f"/admin/projects/{project_id}", f"Project is now {status}")


@router.post("/projects/{project_id}/rotate")
async def project_rotate(project_id: str, request: Request, state: StateDep, db: DbDep,
                         s: AdminSession = Depends(dashboard_session),
                         grace_hours: int = Form(24)) -> Response:
    await check_csrf(request, s)
    svc = ProjectService(db, state.settings, state.keys)
    try:
        creds = await svc.rotate_key(actor(request, s), project_id, grace_hours)
    except AppError as exc:
        await db.rollback()
        return await _project_page(request, db, state, s, project_id, exc.message, 409)
    return render(request, "projects/credentials.html",
                  {"s": s, "project": await svc.get(project_id), "creds": creds, "rotated": True})


@router.post("/projects/{project_id}/revoke")
async def project_revoke(project_id: str, request: Request, state: StateDep, db: DbDep,
                         s: AdminSession = Depends(dashboard_session),
                         key_id: str = Form("")) -> Response:
    await check_csrf(request, s)
    count = await ProjectService(db, state.settings, state.keys).revoke_key(
        actor(request, s), project_id, key_id or None)
    return back(f"/admin/projects/{project_id}", f"Revoked {count} key(s)")


# ---------------- LLM providers ----------------
@router.get("/providers", response_class=HTMLResponse)
async def providers_list(request: Request, db: DbDep,
                         s: AdminSession = Depends(dashboard_session)) -> HTMLResponse:
    return render(request, "providers/list.html", {
        "s": s, "providers": await LLMProviderRepository(db).list(),
        "msg": request.query_params.get("msg")})


def _provider_form_ctx(s, provider=None, error=None, values=None) -> dict[str, Any]:
    return {"s": s, "provider": provider, "error": error, "values": values or {},
            "types": [t.value for t in LLMProviderType],
            "default_urls": {k.value: v or "" for k, v in DEFAULT_BASE_URLS.items()},
            "suggested_models": {k.value: v for k, v in SUGGESTED_MODELS.items()}}


def _params_from_form(form) -> dict[str, Any]:
    params: dict[str, Any] = {}
    for key, cast in (("temperature", float), ("max_tokens", int), ("timeout_seconds", float)):
        raw = form.get(key)
        if raw not in (None, ""):
            try:
                params[key] = cast(raw)
            except ValueError as exc:
                raise AppError(f"{key} must be a number", code="VALIDATION_ERROR",
                               status_code=422) from exc
    return params


@router.get("/providers/new", response_class=HTMLResponse)
async def provider_new(request: Request, s: AdminSession = Depends(dashboard_session)
                       ) -> HTMLResponse:
    return render(request, "providers/form.html", _provider_form_ctx(s))


@router.post("/providers/models", response_class=HTMLResponse)
async def provider_models(request: Request, state: StateDep, db: DbDep,
                          s: AdminSession = Depends(dashboard_session)) -> HTMLResponse:
    """HTMX: look up the models a provider offers for the key typed in the form."""
    await check_csrf(request, s)
    form = await request.form()
    try:
        result = await LLMProviderService(db, state.settings, state.keys,
                                          transport=state.llm_transport).discover_models(
            provider_type=str(form.get("provider_type", "")),
            base_url=str(form.get("base_url") or "") or None,
            api_key=str(form.get("api_key") or "") or None,
            provider_id=str(form.get("provider_id") or "") or None)
    except AppError as exc:
        result = {"live": False, "models": [], "suggested": [], "detail": exc.message}
    return render(request, "providers/_models.html", {"r": result})


@router.post("/providers/new")
async def provider_create(request: Request, state: StateDep, db: DbDep,
                          s: AdminSession = Depends(dashboard_session)) -> Response:
    await check_csrf(request, s)
    form = await request.form()
    values = {k: form.get(k) for k in ("name", "provider_type", "model", "base_url")}
    try:
        await LLMProviderService(db, state.settings, state.keys).create(
            actor(request, s), name=str(form.get("name", "")),
            provider_type=str(form.get("provider_type", "")), model=str(form.get("model", "")),
            base_url=str(form.get("base_url") or "") or None,
            api_key=str(form.get("api_key") or "") or None, params=_params_from_form(form),
            is_default=form.get("is_default") == "on")
    except (AppError, ValueError) as exc:
        await db.rollback()
        msg = exc.message if isinstance(exc, AppError) else "Invalid provider type"
        return render(request, "providers/form.html", _provider_form_ctx(s, None, msg, values), 422)
    return back("/admin/providers", "Provider added")


@router.get("/providers/{provider_id}", response_class=HTMLResponse)
async def provider_edit(provider_id: str, request: Request, state: StateDep, db: DbDep,
                        s: AdminSession = Depends(dashboard_session)) -> HTMLResponse:
    provider = await LLMProviderService(db, state.settings, state.keys).get(provider_id)
    return render(request, "providers/form.html", _provider_form_ctx(s, provider))


@router.post("/providers/{provider_id}")
async def provider_update(provider_id: str, request: Request, state: StateDep, db: DbDep,
                          s: AdminSession = Depends(dashboard_session)) -> Response:
    await check_csrf(request, s)
    form = await request.form()
    svc = LLMProviderService(db, state.settings, state.keys)
    try:
        await svc.update(actor(request, s), provider_id, {
            "name": form.get("name"), "model": form.get("model"),
            "base_url": str(form.get("base_url") or "") or None,
            "api_key": str(form.get("api_key") or "") or None,
            "params": _params_from_form(form),
            "is_active": form.get("is_active") == "on",
            "is_default": form.get("is_default") == "on",
        })
    except AppError as exc:
        await db.rollback()
        provider = await svc.get(provider_id)
        return render(request, "providers/form.html",
                      _provider_form_ctx(s, provider, exc.message), 422)
    return back("/admin/providers", "Provider saved")


@router.post("/providers/{provider_id}/delete")
async def provider_delete(provider_id: str, request: Request, state: StateDep, db: DbDep,
                          s: AdminSession = Depends(dashboard_session)) -> Response:
    await check_csrf(request, s)
    try:
        await LLMProviderService(db, state.settings, state.keys).delete(actor(request, s),
                                                                        provider_id)
    except AppError as exc:
        await db.rollback()
        return back("/admin/providers", exc.message)
    return back("/admin/providers", "Provider deleted")


@router.post("/providers/{provider_id}/test", response_class=HTMLResponse)
async def provider_test(provider_id: str, request: Request, state: StateDep, db: DbDep,
                        s: AdminSession = Depends(dashboard_session)) -> HTMLResponse:
    await check_csrf(request, s)
    result = await LLMProviderService(db, state.settings, state.keys,
                                      transport=state.llm_transport).test(actor(request, s),
                                                                          provider_id)
    return render(request, "providers/_test_result.html", {"result": result})


# ---------------- test console ----------------
CONSOLE_OVERRIDES = ["enable_ocr", "store_original", "store_text", "enable_classification",
                     "enable_extraction", "store_extraction"]


async def _console_ctx(state, db, s, *, error: str | None = None,
                       recent: bool = True) -> dict[str, Any]:
    from app.infrastructure.db.models import Document

    projects = [p for p in await ProjectRepository(db).list(limit=500, cursor=None)
                if p.status == ProjectStatus.ACTIVE]
    providers = [p for p in await LLMProviderRepository(db).list() if p.is_active]
    rows = (await db.scalars(select(Document).where(Document.source == "console")
                             .order_by(Document.id.desc()).limit(15))).all() if recent else []
    return {"s": s, "projects": projects, "recent": rows,
            "names": {p.id: p.name for p in projects}, "result": None, "providers": providers,
            "default_provider": next((p for p in providers if p.is_default), None),
            "ocr_ready": state.ocr is not None, "error": error,
            "max_mb": state.settings.max_upload_mb}


@router.get("/train", response_class=HTMLResponse)
@router.get("/console", response_class=HTMLResponse)
async def console_page(request: Request, state: StateDep, db: DbDep,
                       s: AdminSession = Depends(dashboard_session)) -> HTMLResponse:
    return render(request, "console.html", await _console_ctx(state, db, s))


@router.post("/train", response_class=HTMLResponse)
@router.post("/console", response_class=HTMLResponse)
async def console_run(request: Request, state: StateDep, db: DbDep,
                      s: AdminSession = Depends(dashboard_session)) -> HTMLResponse:
    from app.domain.enums import DocumentSource
    from app.services.processing import DocumentService, parse_extract_fields
    from app.services.projects import ProjectContext
    from app.services.serializers import document_payload

    form = await request.form()
    await check_csrf(request, s)
    upload = form.get("file")
    project = await ProjectRepository(db).get(str(form.get("project_id") or ""))
    error = None
    if project is None or project.status != ProjectStatus.ACTIVE:
        error = "Choose an active project"
    elif upload is None or not hasattr(upload, "read"):
        error = "Choose a PDF file"
    if error:
        return render(request, "console.html", await _console_ctx(state, db, s, error=error), 422)

    ctx = ProjectContext(project_id=project.id, project_name=project.name, key_id="console",
                         settings=ProjectSettings.model_validate(project.settings),
                         allowed_overrides=list(project.allowed_overrides or []))
    overrides: dict[str, Any] = {k: form.get(k) == "on" for k in CONSOLE_OVERRIDES}
    if form.get("llm_provider_id"):
        provider = await LLMProviderRepository(db).get(str(form.get("llm_provider_id")))
        if provider is None or not provider.is_active:
            return await _console_error(request, state, db, s, "Choose an active LLM provider")
        overrides["llm_provider_id"] = provider.id
    svc = DocumentService(db, state.settings, state.keys, state.storage)
    try:
        effective = svc.effective_settings(ctx, overrides, admin=True)
        data = await upload.read(state.settings.max_upload_mb * 1048576 + 1)
        doc, _ = await svc.create(
            ctx, actor(request, s), data=data, filename=upload.filename or "document.pdf",
            content_type=upload.content_type, effective=effective,
            extraction_mode=str(form.get("extraction_mode") or "") or None,
            extract_fields=parse_extract_fields(str(form.get("extract_fields") or "")),
            idempotency_key=None, source=DocumentSource.CONSOLE)
        await db.commit()
    except AppError as exc:
        await db.rollback()
        return await _console_error(request, state, db, s, exc.message)
    outcome = await state.processing().run(doc.id, train=True)
    payload = await document_payload(svc, outcome.document, outcome.extraction)
    texts = {p.page_no: p.text[:3000] for p in (outcome.readability.pages
                                               if outcome.readability else [])}
    return render(request, "console_result.html", {
        "s": s, "project": project, "doc": payload, "texts": texts,
        "effective": effective, "stored": outcome.stored,
        "cls": payload.get("classification"), "ext": payload.get("extracted_data"),
        "training": _training_view(outcome.training, payload.get("extracted_data")),
        "findings": [], "revision": None})


@router.post("/train/{document_id}/revise", response_class=HTMLResponse)
async def train_revise(document_id: str, request: Request, state: StateDep, db: DbDep,
                       s: AdminSession = Depends(dashboard_session)) -> HTMLResponse:
    """Re-run the LLM stages of a training document with the admin's findings."""
    from app.infrastructure.db.models import Document
    from app.services.processing import DocumentService
    from app.services.schemas import SchemaRegistry
    from app.services.serializers import document_payload

    await check_csrf(request, s)
    form = await request.form()
    feedback = " ".join(str(form.get("feedback") or "").split())[:2000]
    doc = await db.get(Document, document_id)
    if doc is None or doc.source != "console":
        raise AppError("Training document not found", code="NOT_FOUND", status_code=404)
    if len(feedback) < 5:
        return _train_action_error(request, s, "Write your findings first (at least a few "
                                               "words), then revise.")
    before = (doc.classification or {}).get("suggested_category") or doc.document_type
    try:
        outcome = await state.processing().revise(document_id, feedback)
    except AppError as exc:
        return _train_action_error(request, s, exc.message)
    await db.refresh(doc)
    after = (outcome.classification or {}).get("suggested_category") or doc.document_type
    proposed = ((outcome.extraction or {}).get("schema") or {}).get("category")
    if after in (None, "other", "unknown") and proposed:
        after = proposed            # the new type the LLM proposed for this document
    reg = SchemaRegistry(db)
    rows = await reg.list()
    targets = []
    for cat in dict.fromkeys(c for c in (after, before) if c and c not in ("other", "unknown")):
        row = next((r for r in rows if r.category == cat and r.status == "approved"), None) \
            or next((r for r in rows if r.category == cat and r.status == "proposed"), None)
        if row:
            targets.append({"id": row.id, "label": row.label, "category": row.category,
                            "changed": cat != after})
    ext_schema = ((outcome.extraction or {}).get("schema") or {})
    if ext_schema.get("id") and ext_schema["id"] not in {t["id"] for t in targets}:
        targets.insert(0, {"id": ext_schema["id"], "label": ext_schema.get("label"),
                           "category": ext_schema.get("category"), "changed": False})
    project = await ProjectRepository(db).get(doc.project_id)
    svc = DocumentService(db, state.settings, state.keys, state.storage)
    payload = await document_payload(svc, doc, outcome.extraction)
    return render(request, "console_result.html", {
        "s": s, "project": project, "doc": payload,
        "texts": {n: t[:3000] for n, t in outcome.texts},
        "effective": ProjectSettings.model_validate(doc.options or {}),
        "stored": outcome.stored, "cls": payload.get("classification"),
        "ext": payload.get("extracted_data"),
        "training": _training_view(outcome.training, payload.get("extracted_data")),
        "findings": (doc.validation or {}).get("findings", []),
        "revision": {"feedback": feedback, "before": before, "after": after,
                     "targets": targets}})


@router.post("/train/{document_id}/save-rule")
async def train_save_rule(document_id: str, request: Request, db: DbDep,
                          s: AdminSession = Depends(dashboard_session)) -> Response:
    from app.services.schemas import SchemaRegistry

    await check_csrf(request, s)
    form = await request.form()
    ids = [str(x) for x in form.getlist("type_id")]
    if not ids:
        return _train_action_error(request, s, "Choose at least one document type")
    reg = SchemaRegistry(db)
    try:
        rows = [await reg.add_rule(actor(request, s), sid, str(form.get("rule") or ""))
                for sid in ids]
        await db.commit()
    except AppError as exc:
        await db.rollback()
        return _train_action_error(request, s, exc.message)
    return back(f"/admin/types/{rows[0].id}",
                "Rule saved for " + ", ".join(r.label for r in rows)
                + ". Future documents will be classified and extracted with it.")


@router.post("/types/{schema_id}/rules/{index}/delete")
async def type_rule_delete(schema_id: str, index: int, request: Request, db: DbDep,
                           s: AdminSession = Depends(dashboard_session)) -> Response:
    from app.services.schemas import SchemaRegistry

    await check_csrf(request, s)
    row = await SchemaRegistry(db).remove_rule(actor(request, s), schema_id, index)
    await db.commit()
    return back(f"/admin/types/{row.id}", "Rule removed")


@router.post("/types/{schema_id}/rules")
async def type_rule_add(schema_id: str, request: Request, db: DbDep,
                        s: AdminSession = Depends(dashboard_session)) -> Response:
    from app.services.schemas import SchemaRegistry

    await check_csrf(request, s)
    form = await request.form()
    try:
        row = await SchemaRegistry(db).add_rule(actor(request, s), schema_id,
                                                str(form.get("rule") or ""))
        await db.commit()
    except AppError as exc:
        await db.rollback()
        return _train_action_error(request, s, exc.message)
    return back(f"/admin/types/{row.id}", "Rule added")


def _training_view(training: dict[str, Any] | None,
                   ext: dict[str, Any] | None) -> dict[str, Any] | None:
    """Shape the training result for the three sections of the Train page."""
    import re

    if not training:
        return None
    total = training.get("samples") or 0
    seen = training.get("seen") or {}

    def count(name: str) -> dict[str, int] | None:
        return {"n": seen.get(name, 0), "of": total} if total else None

    candidates = [dict(f, seen=count(f["name"])) for f in training.get("discovered") or []]
    names = {c["name"] for c in candidates}
    schema_fields = set((ext or {}).get("standard") or {}) if not training["is_new_type"] \
        else set()
    # custom fields the admin typed, found in the document, are candidates too
    for raw_name, f in ((ext or {}).get("custom") or {}).items():
        name = re.sub(r"[^a-z0-9]+", "_", raw_name.lower()).strip("_")[:60]
        if f.get("status") != "found" or len(name) < 2 or not name[0].isalpha() or \
                name in names or name in schema_fields:
            continue
        names.add(name)
        candidates.append({"name": name, "label": raw_name, "type": f.get("type", "string"),
                           "description": f"Custom field '{raw_name}'", "value": f.get("value"),
                           "raw": f.get("raw"), "evidence": f.get("evidence"),
                           "page": f.get("page"), "prevalence": None,
                           "supported": "evidence_not_found_in_document" not in f.get(
                               "warnings", []), "warnings": f.get("warnings", []),
                           "custom": True, "seen": count(name)})
    for c in candidates:
        c["definition"] = {"name": c["name"], "type": c["type"],
                           "description": c.get("description") or c.get("label") or ""}
        c["preselect"] = bool(c["supported"] and (c.get("custom") or
                                                   (c["prevalence"] or 0) >= 0.5))
    return {**training, "candidates": candidates,
            "default_seen": {n: count(n) for n in schema_fields}}


async def _console_error(request, state, db, s, message: str) -> HTMLResponse:
    return render(request, "console.html",
                  await _console_ctx(state, db, s, error=message, recent=False), 422)


# ---------------- extraction schemas ----------------
SCHEMA_FIELD_TYPES = ["string", "text", "date", "number", "currency", "email", "phone",
                      "address", "boolean", "list"]


@router.get("/types", response_class=HTMLResponse)
@router.get("/schemas", response_class=HTMLResponse)
async def schemas_list(request: Request, db: DbDep,
                       s: AdminSession = Depends(dashboard_session)) -> HTMLResponse:
    from app.services.schemas import SchemaRegistry

    reg = SchemaRegistry(db)
    if await reg.ensure_builtins():
        await db.commit()
    rows = await reg.list()
    return render(request, "schemas/list.html", {
        "s": s, "proposed": [r for r in rows if r.status == "proposed"],
        "approved": [r for r in rows if r.status == "approved"],
        "inactive": [r for r in rows if r.status == "inactive"],
        "msg": request.query_params.get("msg")})


def _schema_form_ctx(s, *, base=None, error=None, values=None) -> dict[str, Any]:
    import json

    fields = (values or {}).get("fields_json") or json.dumps(
        base.fields if base else [{"name": "field_name", "type": "string",
                                   "description": "", "required": False}], indent=2)
    return {"s": s, "base": base, "error": error, "types": SCHEMA_FIELD_TYPES,
            "values": {"category": (values or {}).get("category") or (base.category if base
                                                                       else ""),
                       "label": (values or {}).get("label") or (base.label if base else ""),
                       "description": (values or {}).get("description")
                       or ((base.description or "") if base else ""),
                       "fields_json": fields}}


@router.get("/types/new", response_class=HTMLResponse)
@router.get("/schemas/new", response_class=HTMLResponse)
async def schema_new(request: Request, db: DbDep,
                     s: AdminSession = Depends(dashboard_session)) -> HTMLResponse:
    from app.services.schemas import SchemaRegistry

    base = None
    if request.query_params.get("from"):
        base = await SchemaRegistry(db).get(request.query_params["from"])
    return render(request, "schemas/form.html", _schema_form_ctx(s, base=base))


@router.post("/types/new")
@router.post("/schemas/new")
async def schema_create(request: Request, db: DbDep,
                        s: AdminSession = Depends(dashboard_session)) -> Response:
    import json

    from app.services.schemas import SchemaRegistry

    await check_csrf(request, s)
    form = await request.form()
    values = {k: str(form.get(k) or "") for k in ("category", "label", "description",
                                                  "fields_json")}
    try:
        try:
            fields = json.loads(values["fields_json"])
        except json.JSONDecodeError as exc:
            raise AppError(f"Fields must be valid JSON ({exc.msg} at line {exc.lineno})",
                           code="SCHEMA_INVALID", status_code=422) from exc
        row = await SchemaRegistry(db).create_version(
            actor(request, s), category=values["category"], label=values["label"],
            description=values["description"], fields=fields, approve=form.get("approve") == "on")
        await db.commit()
    except AppError as exc:
        await db.rollback()
        return render(request, "schemas/form.html",
                      _schema_form_ctx(s, error=exc.message, values=values), 422)
    return back(f"/admin/types/{row.id}", f"Saved {row.category} v{row.version}")


def _picked_fields(form) -> list[dict[str, Any]]:
    import json

    out = []
    for raw in form.getlist("field"):
        try:
            item = json.loads(str(raw))
        except json.JSONDecodeError as exc:
            raise AppError("Invalid field selection", code="SCHEMA_INVALID",
                           status_code=422) from exc
        if isinstance(item, dict):
            out.append(item)
    if not out:
        raise AppError("Select at least one field", code="SCHEMA_INVALID", status_code=422)
    return out


@router.post("/types/create-from-training")
async def type_from_training(request: Request, db: DbDep,
                             s: AdminSession = Depends(dashboard_session)) -> Response:
    from app.services.schemas import SchemaRegistry

    await check_csrf(request, s)
    form = await request.form()
    try:
        row = await SchemaRegistry(db).create_from_training(
            actor(request, s), category=str(form.get("category") or ""),
            label=str(form.get("label") or ""), description=str(form.get("description") or ""),
            fields=_picked_fields(form),
            from_category=str(form.get("from_category") or "") or None)
        await db.commit()
    except AppError as exc:
        await db.rollback()
        return _train_action_error(request, s, exc.message)
    return back(f"/admin/types/{row.id}",
                f"Created document type {row.label} with {len(row.fields)} fields")


@router.post("/types/{schema_id}/add-fields")
async def type_add_fields(schema_id: str, request: Request, db: DbDep,
                          s: AdminSession = Depends(dashboard_session)) -> Response:
    from app.services.schemas import SchemaRegistry

    await check_csrf(request, s)
    form = await request.form()
    try:
        row = await SchemaRegistry(db).add_fields(actor(request, s), schema_id,
                                                  _picked_fields(form))
        await db.commit()
    except AppError as exc:
        await db.rollback()
        return _train_action_error(request, s, exc.message)
    return back(f"/admin/types/{row.id}",
                f"Added fields: {row.label} is now v{row.version} with {len(row.fields)} fields")


def _train_action_error(request: Request, s, message: str) -> HTMLResponse:
    return render(request, "schemas/action_error.html", {"s": s, "error": message}, 422)


@router.get("/types/{schema_id}", response_class=HTMLResponse)
@router.get("/schemas/{schema_id}", response_class=HTMLResponse)
async def schema_detail(schema_id: str, request: Request, db: DbDep,
                        s: AdminSession = Depends(dashboard_session)) -> HTMLResponse:
    from app.services.intelligence import training_stats
    from app.services.schemas import SchemaRegistry

    reg = SchemaRegistry(db)
    row = await reg.get(schema_id)
    total, seen = await training_stats(db, row.category)
    return render(request, "schemas/detail.html", {
        "s": s, "sc": row, "versions": await reg.list(category=row.category),
        "samples": total, "seen": seen, "msg": request.query_params.get("msg")})


@router.post("/types/{schema_id}/{action}")
@router.post("/schemas/{schema_id}/{action}")
async def schema_action(schema_id: str, action: str, request: Request, db: DbDep,
                        s: AdminSession = Depends(dashboard_session)) -> Response:
    from app.services.schemas import SchemaRegistry

    await check_csrf(request, s)
    reg = SchemaRegistry(db)
    if action == "approve":
        row = await reg.approve(actor(request, s), schema_id)
    elif action == "deactivate":
        row = await reg.deactivate(actor(request, s), schema_id)
    else:
        raise AppError("Unknown action", code="NOT_FOUND", status_code=404)
    await db.commit()
    return back(f"/admin/types/{row.id}", f"{row.category} v{row.version} is now {row.status}")


# ---------------- audit ----------------
@router.get("/audit", response_class=HTMLResponse)
async def audit_page(request: Request, db: DbDep,
                     s: AdminSession = Depends(dashboard_session)) -> HTMLResponse:
    return render(request, "audit.html", {"s": s,
                                          "rows": await AuditRepository(db).recent(limit=200)})
