from __future__ import annotations

from fastapi import APIRouter
from fastapi.responses import JSONResponse
from sqlalchemy import text

from app.api.deps import StateDep

router = APIRouter(tags=["health"])


@router.get("/health", summary="Liveness probe")
async def health() -> dict:
    return {"status": "ok"}


@router.get("/health/ready", summary="Readiness probe (database and Redis)")
async def ready(state: StateDep) -> JSONResponse:
    checks = {"database": False, "redis": False}
    try:
        async with state.engine.connect() as conn:
            await conn.execute(text("SELECT 1"))
        checks["database"] = True
    except Exception:  # noqa: S110 - reported as not ready
        pass
    checks["redis"] = await state.kv.ping()
    ready_ = all(checks.values())
    return JSONResponse({"status": "ready" if ready_ else "not_ready", "checks": checks},
                        status_code=200 if ready_ else 503)
