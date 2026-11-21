import pytest

from app.core.errors import RateLimited
from app.core.kv import MemoryKV
from app.core.ratelimit import enforce_rate_limit


async def test_memory_kv_basics():
    kv = MemoryKV()
    assert await kv.set_if_absent("n", "1", 10) is True
    assert await kv.set_if_absent("n", "1", 10) is False
    assert await kv.incr("c", 10) == 1 and await kv.incr("c", 10) == 2
    await kv.delete("c")
    assert await kv.get("c") is None


async def test_rate_limit_blocks_after_limit():
    kv = MemoryKV()
    for _ in range(3):
        await enforce_rate_limit(kv, "b", 3)
    with pytest.raises(RateLimited) as exc:
        await enforce_rate_limit(kv, "b", 3)
    assert exc.value.retry_after >= 1
