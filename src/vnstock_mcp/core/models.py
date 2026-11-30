"""Neutral market models used by sources and services."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Literal


@dataclass(frozen=True)
class CatalogRow:
    market: str
    venue: str
    symbol: str
    name_vi: str
    name_en: str
    instrument_type: str


@dataclass(frozen=True)
class InstrumentRef:
    market: str
    venue: str
    symbol: str
    name_vi: str
    name_en: str
    instrument_type: str
    quote_currency: str


@dataclass(frozen=True)
class PriceBar:
    time: datetime
    open: float
    high: float
    low: float
    close: float
    volume: int | None


@dataclass(frozen=True)
class PriceSeries:
    bars: list[PriceBar]
    price_unit: Literal["thousand_vnd", "point", "usd_per_troy_ounce"]
    fetched_at: datetime
    adjustment_status: Literal["unknown", "adjusted", "unadjusted"]
    derived_from: Literal["30m", "1D"] | None = None
