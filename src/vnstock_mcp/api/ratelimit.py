"""Giới hạn tốc độ cửa sổ trượt theo IP (trong tiến trình) và xác định IP client."""

from __future__ import annotations

import ipaddress
import math
import time
from collections import deque
from typing import Callable, Iterable

from starlette.requests import Request


class SlidingWindowLimiter:
    def __init__(self, limit: int, window: float = 1.0, clock: Callable[[], float] = time.monotonic, max_keys: int = 10_000) -> None:
        self.limit = limit
        self.window = window
        self._clock = clock
        self._max_keys = max_keys
        self._hits: dict[str, deque[float]] = {}

    def check(self, key: str) -> int:
        """0 nếu được phép (và ghi nhận request); ngược lại số giây nguyên cần chờ."""
        now = self._clock()
        if len(self._hits) >= self._max_keys:
            self._purge(now)
        q = self._hits.setdefault(key, deque())
        while q and now - q[0] >= self.window:
            q.popleft()
        if len(q) >= self.limit:
            return max(1, math.ceil(self.window - (now - q[0])))
        q.append(now)
        return 0

    def _purge(self, now: float) -> None:
        for key in [k for k, q in self._hits.items() if not q or now - q[-1] >= self.window]:
            del self._hits[key]


def parse_networks(values: Iterable[str]) -> list[ipaddress._BaseNetwork]:
    return [ipaddress.ip_network(v.strip(), strict=False) for v in values if v.strip()]


def _in(networks: list, host: str) -> bool:
    try:
        addr = ipaddress.ip_address(host)
    except ValueError:
        return False
    return any(addr in n for n in networks)


def client_ip(request: Request, trusted: list) -> str:
    """IP client; chỉ tin X-Forwarded-For khi kết nối trực tiếp đến từ proxy tin cậy."""
    peer = request.client.host if request.client else "unknown"
    if not trusted or not _in(trusted, peer):
        return peer
    header = request.headers.get("x-forwarded-for", "")
    hops = [h.strip() for h in header.split(",") if h.strip()]
    for hop in reversed(hops):  # lấy hop ngoài cùng không thuộc proxy tin cậy
        if not _in(trusted, hop):
            return hop
    return hops[0] if hops else peer
