"""Mô hình metadata giá dùng chung cho các tool có dữ liệu nến (get_price_history, render_price_chart, compute_indicators)."""

from __future__ import annotations

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, Field

from vnstock_mcp.services.prices import PriceResult
from vnstock_mcp.infra.ssi import SOURCE

Exchange = Literal["HOSE", "HNX", "UPCOM"]
Interval = Literal["1m", "3m", "5m", "15m", "1H", "1D", "1W", "1M"]  # phải khớp prices.INTERVAL_SPECS (có test)


class PriceMetadata(BaseModel):
    source: Literal["ssi", "fhsc"]
    symbol: str
    market: Literal["vn_equity", "global_commodity"] = "vn_equity"
    venue: str | None = None
    currency: Literal["VND", "USD"] = "VND"
    fallback_from: str | None = None
    derived_from: Literal["30m", "1D"] | None = None
    exchange: Exchange | None = Field(None, description="Sàn VN (HOSE/HNX/UPCOM); null với thị trường khác — dùng `market` và `venue`.")
    interval: Interval
    start_date: str
    end_date: str
    fetched_at: datetime
    data_as_of: datetime | None = Field(description="Thời điểm của nến cuối cùng; null nếu không có dữ liệu.")
    timezone: str
    price_unit: Literal["thousand_vnd", "point", "usd_per_troy_ounce"] = Field(description="thousand_vnd: nghìn đồng; point: điểm; usd_per_troy_ounce: USD một ounce troy.")
    adjustment_status: Literal["unknown", "adjusted", "unadjusted"]


def _metadata(result: PriceResult) -> PriceMetadata:
    s = result.security
    is_gold = s.market == "global_commodity"
    return PriceMetadata(
        source="fhsc" if is_gold else SOURCE,  # type: ignore[arg-type]
        symbol=s.symbol,
        market=s.market,
        venue=s.venue or s.exchange,
        currency="USD" if is_gold else "VND",
        exchange=None if is_gold else s.exchange,  # type: ignore[arg-type]
        interval=result.interval,  # type: ignore[arg-type]
        start_date=result.start.isoformat(),
        end_date=result.end.isoformat(),
        fetched_at=result.series.fetched_at,
        data_as_of=result.data_as_of,
        timezone="America/New_York" if is_gold else "Asia/Ho_Chi_Minh",
        price_unit=result.series.price_unit,  # type: ignore[arg-type]
        derived_from=result.series.derived_from,
        adjustment_status=result.series.adjustment_status,  # type: ignore[arg-type]
    )
