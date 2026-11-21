"""ARQ worker: runs document processing off the request path.

Run with:  arq app.workers.worker.WorkerSettings
"""

from __future__ import annotations

import logging
from typing import Any

from arq.connections import RedisSettings

from app.core.config import get_settings
from app.core.logging import configure_logging

log = logging.getLogger("worker")


async def startup(ctx: dict[str, Any]) -> None:
    from app.main import build_state

    settings = get_settings()
    configure_logging(settings.debug)
    ctx["state"] = build_state(settings)


async def shutdown(ctx: dict[str, Any]) -> None:
    state = ctx.get("state")
    if state:
        await state.kv.close()
        await state.engine.dispose()


async def process_document(ctx: dict[str, Any], document_id: str) -> str:
    outcome = await ctx["state"].processing().run(document_id)
    return outcome.document.status


async def heartbeat(ctx: dict[str, Any]) -> str:
    return "ok"


class WorkerSettings:
    functions = [process_document, heartbeat]
    on_startup = startup
    on_shutdown = shutdown
    redis_settings = RedisSettings.from_dsn(get_settings().redis_url)
    max_jobs = 4
    job_timeout = 1800
    max_tries = 2
