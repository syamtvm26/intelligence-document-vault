"""Application factory."""

from __future__ import annotations

import logging
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from starlette.exceptions import HTTPException as StarletteHTTPException

from app.api.envelope import error_body
from app.api.state import AppState
from app.api.v1 import (
    admin_auth,
    admin_llm,
    admin_projects,
    admin_schemas,
    client,
    documents,
    health,
)
from app.core.config import Settings, get_settings
from app.core.errors import AppError, RateLimited
from app.core.kv import build_kv
from app.core.logging import configure_logging
from app.core.middleware import RequestContextMiddleware
from app.dashboard import routes as dashboard
from app.infrastructure.crypto.keys import LocalKeyProvider
from app.infrastructure.db.session import build_engine, build_sessionmaker
from app.infrastructure.storage.local import LocalObjectStorage
from app.services.admin_auth import SessionManager
from app.services.queue import ArqQueue, InlineQueue
from app.services.text_extraction import TesseractOCR, ocr_available

log = logging.getLogger("app")

DESCRIPTION = """
Secure, multi-tenant document intelligence API.

**Client authentication:** send your project key in the `X-API-Key` header.
Projects can additionally require HMAC request signing (`X-Timestamp`, `X-Nonce`, `X-Signature`).
An API key alone is a bearer credential: keep it server-side and rotate it if it leaks.

**Admin authentication:** session cookie from `POST /api/v1/admin/auth/login`; unsafe methods
also need the `X-CSRF-Token` header returned by login.

All responses use the envelope `{success, data | error, request_id}`.
"""


def build_state(settings: Settings) -> AppState:
    engine = build_engine(settings.database_url, echo=False)
    kv = build_kv(settings.redis_url)
    state = AppState(
        settings=settings, engine=engine, sessionmaker=build_sessionmaker(engine), kv=kv,
        keys=LocalKeyProvider(settings.master_key_bytes), sessions=SessionManager(kv, settings),
        storage=LocalObjectStorage(settings.storage_path),
        ocr=TesseractOCR() if ocr_available() else None,
    )
    if settings.redis_url.startswith("memory://"):
        state.queue = InlineQueue(lambda doc_id: state.processing().run(doc_id))
    else:
        state.queue = ArqQueue(settings.redis_url)
    return state


async def _seed_schemas(state: AppState) -> None:
    """Insert built-in extraction schemas if missing. Never blocks startup on failure
    (e.g. migrations not applied yet); the pipeline seeds lazily as well."""
    from app.services.schemas import SchemaRegistry

    try:
        async with state.sessionmaker() as s:
            if await SchemaRegistry(s).ensure_builtins():
                await s.commit()
    except Exception:
        log.warning("built-in schema seeding skipped", exc_info=True)


def create_app(settings: Settings | None = None, state: AppState | None = None) -> FastAPI:
    settings = settings or get_settings()
    configure_logging(settings.debug)

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        app.state.dv = state or build_state(settings)
        if state is None:
            await _seed_schemas(app.state.dv)
        log.info("startup", extra={"extra_fields": {"env": settings.env}})
        yield
        if state is None:
            if app.state.dv.queue:
                await app.state.dv.queue.close()
            await app.state.dv.kv.close()
            await app.state.dv.engine.dispose()

    app = FastAPI(
        title="Document Vault API", version="0.1.0", description=DESCRIPTION, lifespan=lifespan,
        docs_url="/docs", redoc_url="/redoc",
        openapi_tags=[
            {"name": "client", "description": "Endpoints for applications using a project API key"},
            {"name": "documents", "description": "Upload, validate and track documents"},
            {"name": "admin: auth", "description": "Admin session login"},
            {"name": "admin: projects", "description": "Projects and API keys"},
            {"name": "admin: LLM providers", "description": "LLM connections chosen by admins"},
            {"name": "admin: extraction schemas",
             "description": "Versioned field definitions per document category"},
            {"name": "admin: audit", "description": "Audit trail"},
            {"name": "health", "description": "Probes"},
        ],
    )
    app.add_middleware(RequestContextMiddleware, hsts=settings.env == "production")

    @app.exception_handler(AppError)
    async def app_error(request: Request, exc: AppError) -> JSONResponse:
        if request.url.path.startswith("/admin") and exc.status_code == 401:
            return RedirectResponse("/admin/login", status_code=303)  # type: ignore[return-value]
        headers = {"Retry-After": str(exc.retry_after)} if isinstance(exc, RateLimited) else None
        return JSONResponse(error_body(exc.code, exc.message, exc.details),
                            status_code=exc.status_code, headers=headers)

    @app.exception_handler(RequestValidationError)
    async def validation_error(request: Request, exc: RequestValidationError) -> JSONResponse:
        errors = [{k: v for k, v in e.items() if k in ("loc", "msg", "type")} for e in exc.errors()]
        return JSONResponse(error_body("VALIDATION_ERROR", "Request validation failed", errors),
                            status_code=422)

    @app.exception_handler(StarletteHTTPException)
    async def http_error(request: Request, exc: StarletteHTTPException) -> JSONResponse:
        code = {404: "NOT_FOUND", 405: "METHOD_NOT_ALLOWED"}.get(exc.status_code, "HTTP_ERROR")
        return JSONResponse(error_body(code, str(exc.detail)), status_code=exc.status_code)

    @app.exception_handler(Exception)
    async def unhandled(request: Request, exc: Exception) -> JSONResponse:
        log.exception("unhandled error")
        return JSONResponse(error_body("INTERNAL_ERROR", "An unexpected error occurred"),
                            status_code=500)

    for module in (health, client, documents, admin_auth, admin_projects, admin_llm,
                   admin_schemas):
        app.include_router(module.router)
    app.include_router(dashboard.router)
    static_dir = Path(__file__).parent / "dashboard" / "static"
    app.mount("/admin/static", StaticFiles(directory=static_dir), name="static")
    return app


def get_app() -> FastAPI:  # uvicorn factory entrypoint: `uvicorn app.main:get_app --factory`
    return create_app()
