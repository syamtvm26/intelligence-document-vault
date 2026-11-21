"""Fixed-window rate limiting backed by the KV store."""

from __future__ import annotations

import time

from app.core.errors import RateLimited
from app.core.kv import KeyValueStore


async def enforce_rate_limit(kv: KeyValueStore, bucket: str, limit: int,
                             window_seconds: int = 60) -> None:
    window = int(time.time() // window_seconds)
    count = await kv.incr(f"rl:{bucket}:{window}", window_seconds + 5)
    if count > limit:
        retry = window_seconds - int(time.time() % window_seconds)
        raise RateLimited(retry_after=max(retry, 1))
