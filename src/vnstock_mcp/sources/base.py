"""Protocols for data sources."""

from __future__ import annotations

from datetime import date
from typing import Protocol

from vnstock_mcp.core.models import CatalogRow, PriceSeries


class CatalogSource(Protocol):
    def fetch_catalog(self) -> dict[str, list[CatalogRow]]: ...


class OhlcvSource(Protocol):
    def fetch_ohlcv(self, symbol: str, instrument_type: str, start: date, end: date, interval: str) -> PriceSeries: ...
