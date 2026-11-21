"""Background job queue: ARQ on Redis in deployments, in-process tasks for memory mode/tests."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from typing import Protocol


class JobQueue(Protocol):
    async def enqueue_processing(self, document_id: str) -> None: ...
    async def close(self) -> None: ...


class InlineQueue:
    def __init__(self, runner: Callable[[str], Awaitable[object]]) -> None:
        self._runner = runner
        self._tasks: set[asyncio.Task] = set()

    async def enqueue_processing(self, document_id: str) -> None:
        task = asyncio.create_task(self._runner(document_id))
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    async def drain(self) -> None:
        while self._tasks:
            await asyncio.gather(*list(self._tasks), return_exceptions=True)

    async def close(self) -> None:
        await self.drain()


class ArqQueue:
    def __init__(self, redis_url: str) -> None:
        self._url = redis_url
        self._pool = None

    async def enqueue_processing(self, document_id: str) -> None:
        from arq import create_pool
        from arq.connections import RedisSettings

        if self._pool is None:
            self._pool = await create_pool(RedisSettings.from_dsn(self._url))
        await self._pool.enqueue_job("process_document", document_id,
                                     _job_id=f"process:{document_id}")

    async def close(self) -> None:
        if self._pool is not None:
            await self._pool.aclose()
