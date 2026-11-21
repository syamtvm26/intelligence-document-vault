"""ARQ worker. Phase 1 only registers a heartbeat task; document processing tasks
(validation, OCR, classification, extraction, indexing) are added in Phases 2 to 5.

Run with:  arq app.workers.worker.WorkerSettings
"""

from __future__ import annotations

import logging
from typing import Any

from arq.connections import RedisSettings

from app.core.config import get_settings

log = logging.getLogger("worker")


async def heartbeat(ctx: dict[str, Any]) -> str:
    log.info("worker heartbeat")
    return "ok"


class WorkerSettings:
    functions = [heartbeat]
    redis_settings = RedisSettings.from_dsn(get_settings().redis_url)
    max_jobs = 10
    job_timeout = 300
