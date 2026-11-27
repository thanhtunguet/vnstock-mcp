"""Cache TTL bất đồng bộ dùng chung: LRU, gộp request trùng đang chạy, không cache lỗi.

Giống hành vi của `PriceService._load` nhưng TTL truyền theo từng lần gọi, vì dữ liệu của phiên đã
chốt được giữ lâu hơn dữ liệu đang chạy.
"""

from __future__ import annotations

import asyncio
import time
from collections import OrderedDict
from typing import Awaitable, Callable, Generic, Hashable, TypeVar

K = TypeVar("K", bound=Hashable)
V = TypeVar("V")


class AsyncTtlCache(Generic[K, V]):
    def __init__(self, max_entries: int = 256, clock: Callable[[], float] = time.monotonic) -> None:
        self._max = max_entries
        self._clock = clock
        self._data: OrderedDict[K, tuple[float, V]] = OrderedDict()
        self._inflight: dict[K, asyncio.Task[V]] = {}

    def __len__(self) -> int:
        return len(self._data)

    async def get(self, key: K, factory: Callable[[], Awaitable[V]], ttl: float) -> V:
        """Trả giá trị còn hạn; nếu chưa có thì gọi `factory` một lần (các lời gọi trùng chờ chung)."""
        hit = self._data.get(key)
        if hit and hit[0] > self._clock():
            self._data.move_to_end(key)
            return hit[1]
        task = self._inflight.get(key)
        if task is None:
            task = asyncio.ensure_future(factory())
            self._inflight[key] = task

            def _done(t: asyncio.Task[V], key: K = key) -> None:
                self._inflight.pop(key, None)
                if t.cancelled() or t.exception() is not None:
                    return  # người gọi đã nhận lỗi; không cache
                self._data[key] = (self._clock() + ttl, t.result())
                self._data.move_to_end(key)
                while len(self._data) > self._max:
                    self._data.popitem(last=False)

            task.add_done_callback(_done)
        return await asyncio.shield(task)

    def clear(self) -> None:
        self._data.clear()
