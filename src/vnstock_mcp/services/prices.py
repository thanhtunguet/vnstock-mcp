"""Lấy giá lịch sử: resolve mã, kiểm tra khoảng ngày, cache ngắn hạn và gộp truy vấn trùng."""

from __future__ import annotations

import asyncio
import logging
import time
from collections import OrderedDict
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo
from typing import Awaitable, Callable

from psycopg_pool import AsyncConnectionPool

from vnstock_mcp.core.config import Settings
from vnstock_mcp.core.errors import (
    AmbiguousSymbol,
    InvalidInput,
    InvalidRange,
    RangeTooLarge,
    UnknownSymbol,
    UnsupportedInstrument,
    UnsupportedInterval,
    UnsupportedMarket,
)
from vnstock_mcp.core.flags import market_enabled
from vnstock_mcp.core.normalize import normalize_symbol
from vnstock_mcp.infra.ssi import PRICE_ASSET, VN_TZ, PriceSeries, fetch_ohlcv
from vnstock_mcp.sources.fhsc import fetch_ohlcv as fetch_fhsc_ohlcv
from vnstock_mcp.sources.router import SourceRouter
from vnstock_mcp.services.resample import resample_daily_monthly, resample_daily_weekly

log = logging.getLogger(__name__)



@dataclass(frozen=True)
class IntervalSpec:
    code: str
    label: str  # mô tả cho người/AI đọc
    max_days: int  # số ngày lịch tối đa mỗi lần gọi (giữ số nến ≲ 700 để phản hồi gọn)
    period: bool  # True: nến ngày/tuần/tháng gắn nhãn bằng `date`; False: nến trong ngày gắn `timestamp`


# Các khung SSI cung cấp (1W, 1M do vnstock gộp từ nến ngày). SSI không có 30m, 4H.
INTERVAL_SPECS: tuple[IntervalSpec, ...] = (
    IntervalSpec("1m", "1 phút", 3, False),
    IntervalSpec("3m", "3 phút", 7, False),
    IntervalSpec("5m", "5 phút", 14, False),
    IntervalSpec("15m", "15 phút", 30, False),
    IntervalSpec("1H", "1 giờ", 120, False),
    IntervalSpec("1D", "1 ngày", 730, True),
    IntervalSpec("1W", "1 tuần", 1825, True),
    IntervalSpec("1M", "1 tháng", 3650, True),
)
SPEC_BY_CODE = {s.code: s for s in INTERVAL_SPECS}
INTERVALS = tuple(SPEC_BY_CODE)


def interval_help() -> str:
    """Mô tả khung nến và giới hạn khoảng ngày, dùng chung cho mô tả tool để không lệch với validate_range."""
    return "; ".join(f"{s.code} = {s.label} (tối đa {s.max_days} ngày)" for s in INTERVAL_SPECS)


def _period_end(bar_date: date, interval: str) -> date:
    """Ngày cuối của kỳ mà nến đại diện (nến tuần gắn thứ Hai, nến tháng gắn mùng 1)."""
    if interval == "1W":
        return bar_date + timedelta(days=6)
    if interval == "1M":
        first_next = (bar_date.replace(day=1) + timedelta(days=32)).replace(day=1)
        return first_next - timedelta(days=1)
    return bar_date


@dataclass(frozen=True)
class Security:
    exchange: str
    symbol: str
    name_vi: str
    name_en: str
    instrument_type: str
    market: str = "vn_equity"
    venue: str = ""


@dataclass(frozen=True)
class PriceResult:
    security: Security
    interval: str
    start: date
    end: date
    series: PriceSeries

    @property
    def data_as_of(self) -> datetime | None:
        return self.series.bars[-1].time if self.series.bars else None


Fetcher = Callable[[str, str, date, date, str], PriceSeries]


def validate_range(start: date, end: date, interval: str) -> None:
    if interval not in INTERVALS:
        raise InvalidInput(f"interval phải là một trong {', '.join(INTERVALS)}.")
    if end < start:
        raise InvalidRange("end_date phải không sớm hơn start_date.")
    if start > datetime.now(VN_TZ).date():
        raise InvalidRange("start_date nằm trong tương lai.")
    days = (end - start).days + 1
    limit = SPEC_BY_CODE[interval].max_days
    if days > limit:
        raise RangeTooLarge(
            f"Khoảng {days} ngày vượt giới hạn {limit} ngày cho khung {interval}. "
            "Hãy thu hẹp khoảng ngày hoặc dùng khung nến lớn hơn.",
            details={"max_days": limit, "requested_days": days, "interval": interval},
        )


class PriceService:
    def __init__(
        self, pool: AsyncConnectionPool, settings: Settings, fetcher: Fetcher = fetch_ohlcv, clock: Callable[[], float] = time.monotonic
    ) -> None:
        self.pool = pool
        self.settings = settings
        self._fetcher = fetcher
        self._clock = clock
        self._cache: OrderedDict[tuple, tuple[float, PriceResult]] = OrderedDict()
        self._inflight: dict[tuple, asyncio.Task[PriceResult]] = {}
        self._sem = asyncio.Semaphore(settings.ssi_concurrency)
        self._router = SourceRouter()

    async def resolve(self, symbol: str, exchange: str | None = None) -> Security:
        sym = normalize_symbol(symbol)
        if not sym:
            raise InvalidInput("Mã chứng khoán trống hoặc không hợp lệ.")
        async with self.pool.connection() as conn:
            cur = await conn.execute(
                "SELECT exchange, symbol, name_vi, name_en, instrument_type, is_active FROM securities "
                "WHERE symbol_norm = %s AND (%s::text IS NULL OR exchange = %s) ORDER BY exchange",
                (sym, exchange, exchange),
            )
            rows = await cur.fetchall()
        active = [r for r in rows if r["is_active"]]
        rows = active or rows  # mã đã ngừng hoạt động vẫn tra được lịch sử nếu không có mã đang hoạt động trùng
        if not rows:
            raise UnknownSymbol(
                f"Không tìm thấy mã '{sym}'" + (f" trên sàn {exchange}" if exchange else "") + ". Dùng search_symbols để tìm mã.",
                details={"symbol": sym, "exchange": exchange},
            )
        if len(rows) > 1:
            candidates = [{"exchange": r["exchange"], "symbol": r["symbol"], "name_vi": r["name_vi"]} for r in rows]
            raise AmbiguousSymbol(
                f"Mã '{sym}' có trên nhiều sàn, hãy chỉ định exchange.", details={"candidates": candidates}
            )
        r = rows[0]
        return Security(r["exchange"], r["symbol"], r["name_vi"], r["name_en"], r["instrument_type"])

    async def get(
        self,
        symbol: str,
        exchange: str | None,
        start: date,
        end: date,
        interval: str,
        market: str = "vn_equity",
        source: str = "auto",
    ) -> PriceResult:
        validate_range(start, end, interval)  # kiểm tra đầu vào rẻ trước khi chạm DB/nguồn
        sources = self._router.sources(market, "ohlcv")
        if not sources:
            raise UnsupportedMarket(f"Thị trường '{market}' không được hỗ trợ.", details={"market": market})
        if source != "auto" and source not in sources:
            raise InvalidInput(
                f"Nguồn '{source}' không cung cấp dữ liệu giá cho thị trường {market}.",
                details={"market": market, "valid_sources": list(sources)},
            )
        source = sources[0]  # `auto` và nguồn chỉ định tường minh dùng chung khóa cache
        if not await market_enabled(self.pool, market):
            raise UnsupportedMarket(f"Thị trường '{market}' chưa được bật.", details={"market": market})
        if market == "global_commodity":
            if interval not in {"1D", "1W", "1M"}:
                raise UnsupportedInterval(
                    "Khung nến này chưa hỗ trợ cho vàng giao ngay.",
                    details={"valid_intervals": ["1D", "1W", "1M"]},
                )
            sym = normalize_symbol(symbol)
            if sym != "XAU":
                raise UnsupportedInstrument("Đợt này chỉ hỗ trợ vàng giao ngay XAU/USD.", details={"symbol": sym})
            security = Security("OTC", "XAU", "Vàng giao ngay", "Gold spot", "commodity", "global_commodity", "OTC")
        else:
            security = await self.resolve(symbol, exchange)
        if security.instrument_type not in PRICE_ASSET and security.market != "global_commodity":
            raise UnsupportedInstrument(
                f"Loại chứng khoán '{security.instrument_type}' của {security.symbol} chưa có dữ liệu giá từ SSI.",
                details={"instrument_type": security.instrument_type},
            )
        key = (security.market, security.venue or security.exchange, security.symbol, source, start, end, interval)
        return await self._load(key, lambda: self._fetch(security, start, end, interval))

    async def _fetch(self, security: Security, start: date, end: date, interval: str) -> PriceResult:
        sem = asyncio.Semaphore(self.settings.fhsc_concurrency) if security.market == "global_commodity" else self._sem
        async with sem:
            if security.market == "global_commodity":
                series = await asyncio.to_thread(fetch_fhsc_ohlcv, security.symbol, security.instrument_type, start, end, interval)
            else:
                series = await asyncio.to_thread(self._fetcher, security.instrument_type, security.symbol, start, end, interval)
        # Cả hai đầu tính theo giờ Việt Nam; loại nến ngoài khoảng nếu nguồn trả dư. Nến tuần/tháng giữ lại
        # khi kỳ của nó giao với khoảng đã chọn (nhãn ngày là đầu kỳ, có thể sớm hơn start_date).
        bars = []
        market_tz = ZoneInfo("America/New_York") if security.market == "global_commodity" else VN_TZ
        for b in series.bars:
            d = b.time.astimezone(market_tz).date()
            if _period_end(d, interval) >= start and d <= end:
                bars.append(b)
        if security.market == "global_commodity" and interval == "1W":
            bars = resample_daily_weekly(bars)
        elif security.market == "global_commodity" and interval == "1M":
            bars = resample_daily_monthly(bars)
        series = PriceSeries(bars, series.price_unit, series.fetched_at, series.adjustment_status, series.derived_from)
        return PriceResult(security, interval, start, end, series)

    async def _load(self, key: tuple, factory: Callable[[], Awaitable[PriceResult]]) -> PriceResult:
        now = self._clock()
        hit = self._cache.get(key)
        if hit and hit[0] > now:
            self._cache.move_to_end(key)
            return hit[1]
        task = self._inflight.get(key)
        if task is None:
            task = asyncio.ensure_future(factory())
            self._inflight[key] = task

            def _done(t: asyncio.Task[PriceResult], key: tuple = key) -> None:
                self._inflight.pop(key, None)
                if t.cancelled() or t.exception() is not None:
                    return  # người gọi đã nhận lỗi; không cache
                self._cache[key] = (self._clock() + self.settings.price_cache_ttl_seconds, t.result())
                self._cache.move_to_end(key)
                while len(self._cache) > self.settings.price_cache_max_entries:
                    self._cache.popitem(last=False)

            task.add_done_callback(_done)
        return await asyncio.shield(task)
