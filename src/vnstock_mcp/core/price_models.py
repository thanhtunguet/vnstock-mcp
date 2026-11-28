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
    source: Literal["ssi"]
    symbol: str
    exchange: Exchange
    interval: Interval
    start_date: str
    end_date: str
    fetched_at: datetime
    data_as_of: datetime | None = Field(description="Thời điểm của nến cuối cùng; null nếu không có dữ liệu.")
    timezone: str
    price_unit: Literal["thousand_vnd", "point"] = Field(description="thousand_vnd: nghìn đồng; point: điểm (chỉ số, phái sinh).")
    adjustment_status: Literal["unknown", "adjusted", "unadjusted"]


def _metadata(result: PriceResult) -> PriceMetadata:
    s = result.security
    return PriceMetadata(
        source=SOURCE,  # type: ignore[arg-type]
        symbol=s.symbol,
        exchange=s.exchange,  # type: ignore[arg-type]
        interval=result.interval,  # type: ignore[arg-type]
        start_date=result.start.isoformat(),
        end_date=result.end.isoformat(),
        fetched_at=result.series.fetched_at,
        data_as_of=result.data_as_of,
        timezone="Asia/Ho_Chi_Minh",
        price_unit=result.series.price_unit,  # type: ignore[arg-type]
        adjustment_status=result.series.adjustment_status,  # type: ignore[arg-type]
    )
