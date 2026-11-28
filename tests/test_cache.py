import asyncio

import pytest

from vnstock_mcp.infra.cache import AsyncTtlCache


class Clock:
    def __init__(self):
        self.t = 0.0

    def __call__(self):
        return self.t


def make():
    clock = Clock()
    return AsyncTtlCache(max_entries=2, clock=clock), clock


async def test_hit_then_expiry():
    cache, clock = make()
    calls = []

    async def f():
        calls.append(1)
        return len(calls)

    assert await cache.get("k", f, ttl=10) == 1
    clock.t = 9.9
    assert await cache.get("k", f, ttl=10) == 1
    clock.t = 10.0
    assert await cache.get("k", f, ttl=10) == 2


async def test_ttl_is_per_call():
    cache, clock = make()

    async def f():
        return object()

    short = await cache.get("short", f, ttl=1)
    long = await cache.get("long", f, ttl=100)
    clock.t = 5
    assert await cache.get("short", f, ttl=1) is not short
    assert await cache.get("long", f, ttl=100) is long


async def test_lru_eviction():
    cache, _ = make()
    calls = []

    def factory(k):
        async def f():
            calls.append(k)
            return k

        return f

    for k in ("a", "b"):
        await cache.get(k, factory(k), 100)
    await cache.get("a", factory("a"), 100)  # a mới dùng gần nhất
    await cache.get("c", factory("c"), 100)  # đẩy b ra
    assert len(cache) == 2
    await cache.get("a", factory("a"), 100)
    await cache.get("b", factory("b"), 100)
    assert calls == ["a", "b", "c", "b"]


async def test_concurrent_calls_share_one_factory_call():
    cache, _ = make()
    n = 0
    gate = asyncio.Event()

    async def f():
        nonlocal n
        n += 1
        await gate.wait()
        return "v"

    tasks = [asyncio.ensure_future(cache.get("k", f, 10)) for _ in range(3)]
    await asyncio.sleep(0)
    gate.set()
    assert await asyncio.gather(*tasks) == ["v"] * 3
    assert n == 1


async def test_errors_are_not_cached():
    cache, _ = make()
    n = 0

    async def f():
        nonlocal n
        n += 1
        if n == 1:
            raise RuntimeError("boom")
        return "ok"

    with pytest.raises(RuntimeError):
        await cache.get("k", f, 10)
    assert await cache.get("k", f, 10) == "ok"
    assert n == 2


async def test_cancelled_caller_does_not_cancel_shared_fetch():
    cache, _ = make()
    gate = asyncio.Event()

    async def f():
        await gate.wait()
        return "v"

    first = asyncio.ensure_future(cache.get("k", f, 10))
    await asyncio.sleep(0)
    second = asyncio.ensure_future(cache.get("k", f, 10))
    await asyncio.sleep(0)
    first.cancel()
    gate.set()
    assert await second == "v"
