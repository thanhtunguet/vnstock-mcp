"""Route capabilities to ordered sources."""

from __future__ import annotations

import asyncio


class SourceRouter:
    def __init__(self, routes: dict[tuple[str, str], tuple[str, ...]] | None = None) -> None:
        self.routes = routes or {
            ("vn_equity", "catalog"): ("ssi",),
            ("vn_equity", "ohlcv"): ("ssi",),
            ("vn_equity", "quote"): ("ssi",),
            ("vn_equity", "corporate_actions"): ("ssi",),
            ("vn_equity", "index_overview"): ("ssi",),
            ("global_commodity", "catalog"): ("fhsc",),
            ("global_commodity", "ohlcv"): ("fhsc",),
        }
        self.semaphores = {"ssi": asyncio.Semaphore(4), "fhsc": asyncio.Semaphore(1)}

    def sources(self, market: str, capability: str) -> tuple[str, ...]:
        return self.routes.get((market, capability), ())
