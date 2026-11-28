"""Báo giá phiên gần nhất cho `get_quote`: tham chiếu, trần, sàn, giá hiện tại/đóng cửa, thanh khoản, khối ngoại.

Nguồn: SSI `data-securitiesSummary` (dòng phiên), `data-masterdata` (tham chiếu/trần/sàn) và
`data-securitiesByBoard` (ngành ICB, số cổ phiếu niêm yết). Đơn vị và hành vi đã khảo sát nằm ở
docs/plans/ssi-data-fields.md. Mô tả tool nháp để WP7 đăng ký nằm ở `TOOL_DESCRIPTION`.
"""

from __future__ import annotations

import asyncio
import logging
import time
from dataclasses import dataclass
from datetime import date, datetime, time as dtime, timedelta
from typing import Any, Callable, Literal

from pydantic import BaseModel, Field

from vnstock_mcp.infra.cache import AsyncTtlCache
from vnstock_mcp.core.config import Settings
from vnstock_mcp.core.errors import DomainError, UnsupportedInstrument
from vnstock_mcp.services.market_calendar import bar_state, is_trading_day, last_closed_session
from vnstock_mcp.services.prices import PriceService, Security
from vnstock_mcp.infra.ssi import (
    SOURCE,
    VN_TZ,
    DailySummary,
    PriceBar,
    PriceLimits,
    SecurityDetail,
    fetch_daily_summary,
    fetch_price_limits,
    fetch_security_detail,
)

log = logging.getLogger(__name__)

QUOTE_INSTRUMENTS = ("stock", "etf", "covered_warrant")
LOOKBACK_DAYS = 7  # khoảng ngày lịch tìm dòng `summary` mới nhất
MARKET_OPEN = dtime(9, 0)
DETAIL_TTL_SECONDS = 24 * 3600
LIMITS_TTL_LIVE_SECONDS = 600  # trần/sàn của hôm nay cố định trong ngày; cache ngắn để bắt kịp lúc SSI công bố buổi sáng
VND_PER_THOUSAND = 1000

TOOL_DESCRIPTION = (
    "Báo giá của một mã trong phiên giao dịch gần nhất: giá tham chiếu, trần, sàn, giá mở/cao/thấp, giá hiện tại "
    "hoặc đóng cửa, thay đổi so với tham chiếu, khối lượng và giá trị khớp lệnh, thỏa thuận, giao dịch khối ngoại "
    "(mua, bán, mua ròng), room ngoại còn lại, số cổ phiếu niêm yết, vốn hóa và ngành ICB. "
    "Hỗ trợ cổ phiếu (stock), chứng chỉ quỹ ETF (etf) và chứng quyền (covered_warrant); loại khác trả lỗi "
    "UNSUPPORTED_INSTRUMENT. Nếu mã có trên nhiều sàn, truyền thêm exchange. "
    "Đơn vị: giá tính bằng nghìn đồng (price_unit = thousand_vnd, ví dụ 44.6 là 44.600 đồng); giá trị giao dịch và "
    "vốn hóa tính bằng đồng (*_value_vnd, market_cap_vnd); khối lượng là số cổ phiếu. "
    "Giá trần, sàn và tham chiếu là của trading_date (ngày của dữ liệu), không phải của ngày hôm nay nếu trading_date "
    "là phiên trước đó. data_state = in_progress nghĩa là phiên chưa chốt (trước 15:00 của ngày giao dịch), các số "
    "liệu còn thay đổi; final là số liệu đã chốt. last_price_source cho biết giá lấy từ dòng tổng hợp ngày "
    "(daily_summary) hay từ nến 1 phút gần nhất khi SSI chưa có dòng của hôm nay (intraday_bar); trường hợp sau "
    "chỉ có giá, mở/cao/thấp, khối lượng khớp, tham chiếu, trần, sàn, còn khối ngoại và giá trị khớp lệnh là null. "
    "Trường nào SSI không cung cấp thì là null, không được tự suy ra (ví dụ không tự tính trần/sàn). "
    "Dữ liệu được cache khoảng 30 giây trong phiên và 1 giờ sau khi chốt. Không có dữ liệu trong 7 ngày gần nhất thì "
    "trả về các trường số là null. Muốn xem lịch sử nến hoặc diễn biến giá nhiều ngày, hãy dùng get_price_history; "
    "tool này chỉ cho một thời điểm duy nhất."
)

DataState = Literal["final", "in_progress"]
LastPriceSource = Literal["daily_summary", "intraday_bar"]
Exchange = Literal["HOSE", "HNX", "UPCOM"]


class QuoteOutput(BaseModel):
    symbol: str
    exchange: Exchange
    name_vi: str | None = Field(None, description="Tên tiếng Việt của chứng khoán.")
    trading_date: date | None = Field(
        None, description="Ngày giao dịch của dữ liệu (giờ Việt Nam). Giá trần, sàn, tham chiếu là của ngày này. Null nếu không có dữ liệu trong 7 ngày gần nhất."
    )
    data_state: DataState = Field(description="final: phiên đã chốt; in_progress: phiên của hôm nay chưa tới 15:00, số liệu còn thay đổi.")
    last_price_source: LastPriceSource | None = Field(
        None, description="daily_summary: dòng tổng hợp ngày của SSI; intraday_bar: nến 1 phút gần nhất khi SSI chưa có dòng hôm nay; null nếu không có giá."
    )
    reference_price: float | None = Field(None, description="Giá tham chiếu (nghìn đồng).")
    ceiling_price: float | None = Field(None, description="Giá trần của trading_date (nghìn đồng).")
    floor_price: float | None = Field(None, description="Giá sàn của trading_date (nghìn đồng).")
    open: float | None = Field(None, description="Giá mở cửa (nghìn đồng).")
    high: float | None = Field(None, description="Giá cao nhất (nghìn đồng).")
    low: float | None = Field(None, description="Giá thấp nhất (nghìn đồng).")
    last_price: float | None = Field(None, description="Giá khớp gần nhất, hoặc giá đóng cửa khi data_state = final (nghìn đồng).")
    change: float | None = Field(None, description="last_price trừ giá tham chiếu (nghìn đồng).")
    change_pct: float | None = Field(None, description="Thay đổi so với giá tham chiếu, tính theo phần trăm.")
    matched_volume: int | None = Field(None, description="Khối lượng khớp lệnh (cổ phiếu).")
    matched_value_vnd: int | None = Field(None, description="Giá trị khớp lệnh (đồng).")
    put_through_volume: int | None = Field(None, description="Khối lượng thỏa thuận (cổ phiếu).")
    put_through_value_vnd: int | None = Field(None, description="Giá trị thỏa thuận (đồng).")
    foreign_buy_volume: int | None = Field(None, description="Khối lượng khối ngoại mua (cổ phiếu).")
    foreign_sell_volume: int | None = Field(None, description="Khối lượng khối ngoại bán (cổ phiếu).")
    foreign_net_volume: int | None = Field(None, description="Khối ngoại mua ròng theo khối lượng (mua trừ bán, cổ phiếu).")
    foreign_buy_value_vnd: int | None = Field(None, description="Giá trị khối ngoại mua (đồng).")
    foreign_sell_value_vnd: int | None = Field(None, description="Giá trị khối ngoại bán (đồng).")
    foreign_net_value_vnd: int | None = Field(None, description="Khối ngoại mua ròng theo giá trị (mua trừ bán, đồng).")
    foreign_room_remaining: int | None = Field(None, description="Room ngoại còn lại (cổ phiếu).")
    listed_shares: int | None = Field(None, description="Số cổ phiếu niêm yết.")
    market_cap_vnd: int | None = Field(None, description="Vốn hóa (đồng) = số cổ phiếu niêm yết x last_price x 1000.")
    icb_industry: str | None = Field(None, description="Tên ngành ICB (một cấp) theo SSI.")
    price_unit: Literal["thousand_vnd"] = "thousand_vnd"
    source: Literal["ssi"] = "ssi"
    fetched_at: datetime
    data_as_of: datetime | None = Field(
        None,
        description="Thời điểm của số liệu: nến 1 phút cuối cùng khi dùng intraday_bar; 15:00 của trading_date khi đã chốt; lúc lấy dữ liệu khi in_progress. Null nếu không có dữ liệu.",
    )


class _Uncacheable(Exception):
    """Mang một kết quả thiếu dữ liệu phụ ra khỏi cache để không giữ nó cả giờ."""

    def __init__(self, output: QuoteOutput) -> None:
        super().__init__("quote thiếu dữ liệu phụ")
        self.output = output


class _NoLimits(Exception):
    """SSI chưa có bảng trần/sàn của ngày đó; không cache kết quả rỗng."""


@dataclass
class _Intraday:
    last: float
    open: float
    high: float
    low: float
    volume: int
    as_of: datetime


def _intraday_from_bars(bars: list[PriceBar], day: date) -> _Intraday | None:
    todays = sorted((b for b in bars if b.time.astimezone(VN_TZ).date() == day), key=lambda b: b.time)
    if not todays:
        return None
    return _Intraday(
        last=todays[-1].close,
        open=todays[0].open,
        high=max(b.high for b in todays),
        low=min(b.low for b in todays),
        volume=sum(b.volume for b in todays),
        as_of=todays[-1].time,
    )


def _diff(a: int | None, b: int | None) -> int | None:
    return None if a is None or b is None else a - b


class QuoteService:
    def __init__(
        self,
        prices: PriceService,
        settings: Settings,
        *,
        fetch_summary: Callable[[str, date, date], list[DailySummary]] = fetch_daily_summary,
        fetch_limits: Callable[[date], dict[str, PriceLimits]] = fetch_price_limits,
        fetch_detail: Callable[[str], SecurityDetail | None] = fetch_security_detail,
        clock: Callable[[], float] = time.monotonic,
        now: Callable[[], datetime] = lambda: datetime.now(VN_TZ),
        ttl_live: float = 30,
        ttl_final: float = 3600,
    ) -> None:
        self.prices = prices
        self.settings = settings
        self._fetch_summary = fetch_summary
        self._fetch_limits = fetch_limits
        self._fetch_detail = fetch_detail
        self._now = now
        self.ttl_live = ttl_live
        self.ttl_final = ttl_final
        self._sem = asyncio.Semaphore(settings.ssi_concurrency)
        self._quotes: AsyncTtlCache[tuple, QuoteOutput] = AsyncTtlCache(max_entries=512, clock=clock)
        self._limits: AsyncTtlCache[date, dict[str, PriceLimits]] = AsyncTtlCache(max_entries=4, clock=clock)
        self._details: AsyncTtlCache[str, SecurityDetail | None] = AsyncTtlCache(max_entries=1024, clock=clock)

    @property
    def _holidays(self) -> tuple[date, ...]:
        return tuple(self.settings.market_extra_holidays)

    async def get(self, symbol: str, exchange: str | None = None) -> QuoteOutput:
        security = await self.prices.resolve(symbol, exchange)
        if security.instrument_type not in QUOTE_INSTRUMENTS:
            raise UnsupportedInstrument(
                f"get_quote chưa hỗ trợ loại chứng khoán '{security.instrument_type}' của {security.symbol}. "
                f"Chỉ hỗ trợ: {', '.join(QUOTE_INSTRUMENTS)}.",
                details={"instrument_type": security.instrument_type},
            )
        now = self._now()
        holidays = self._holidays
        state = bar_state(now.astimezone(VN_TZ).date(), now, holidays)
        # Khóa theo trạng thái phiên và phiên đã chốt gần nhất: sang phiên mới thì khóa đổi, không giữ báo giá cũ quá ranh giới 15:00.
        key = (security.exchange, security.symbol, state, last_closed_session(now, holidays))
        ttl = self.ttl_live if state == "in_progress" else self.ttl_final
        try:
            return await self._quotes.get(key, lambda: self._build(security, now), ttl)
        except _Uncacheable as degraded:
            return degraded.output

    # -- nguồn dữ liệu (blocking -> thread, giới hạn đồng thời) ------------------------------------

    async def _call(self, fn: Callable[..., Any], *args: Any) -> Any:
        async with self._sem:
            return await asyncio.to_thread(fn, *args)

    async def _load_detail(self, symbol: str) -> tuple[SecurityDetail | None, bool]:
        """Trả (chi tiết, thành công). Lỗi nguồn phụ không bao giờ ném ra ngoài."""
        try:
            detail = await self._details.get(symbol, lambda: self._call(self._fetch_detail, symbol), DETAIL_TTL_SECONDS)
            return detail, True
        except Exception as exc:  # noqa: BLE001 - nguồn phụ không được làm hỏng quote
            log.warning("Không lấy được chi tiết chứng khoán %s: %s", symbol, exc)
            return None, False

    async def _load_limits(self, day: date, today: date, state: DataState) -> dict[str, PriceLimits]:
        ttl = self.ttl_final if day < today or state == "final" else LIMITS_TTL_LIVE_SECONDS

        async def factory() -> dict[str, PriceLimits]:
            table = await self._call(self._fetch_limits, day)
            if not table:
                raise _NoLimits
            return table

        return await self._limits.get(day, factory, ttl)

    async def _load_intraday(self, security: Security, today: date) -> _Intraday | None:
        try:
            result = await self.prices.get(security.symbol, security.exchange, today, today, "1m")
        except DomainError as exc:  # có tổng hợp ngày hôm trước để dùng; nến phút chỉ là bổ sung
            log.warning("Không lấy được nến 1m của %s: %s", security.symbol, exc)
            return None
        return _intraday_from_bars(result.series.bars, today)

    # -- ghép báo giá -------------------------------------------------------------------------------

    async def _build(self, security: Security, now: datetime) -> QuoteOutput:
        now = now.astimezone(VN_TZ)
        today = now.date()
        holidays = self._holidays
        detail_task = asyncio.ensure_future(self._load_detail(security.symbol))
        degraded = False
        try:
            summaries = await self._call(self._fetch_summary, security.symbol, today - timedelta(days=LOOKBACK_DAYS), today)
            row = max(summaries, key=lambda s: s.trading_date) if summaries else None
            if row is not None and row.trading_date > today:
                row = None

            intraday: _Intraday | None = None
            session_open = bar_state(today, now, holidays) == "in_progress" and is_trading_day(today, holidays) and now.time() >= MARKET_OPEN
            if session_open and (row is None or row.trading_date < today or row.close is None):
                intraday = await self._load_intraday(security, today)
                if intraday is not None and row is not None and row.trading_date < today:
                    row = None  # dòng của phiên trước không thuộc về phiên đang chạy

            trading_date = today if intraday is not None else (row.trading_date if row is not None else None)

            limits: PriceLimits | None = None
            if trading_date is not None:
                try:
                    state_today = bar_state(today, now, holidays)
                    table = await self._load_limits(trading_date, today, state_today)
                    limits = table.get(security.symbol)
                except _NoLimits:
                    pass
                except Exception as exc:  # noqa: BLE001
                    log.warning("Không lấy được trần/sàn ngày %s: %s", trading_date, exc)
                    degraded = True

            detail, detail_ok = await detail_task
            degraded = degraded or not detail_ok
        except BaseException:
            detail_task.cancel()
            raise

        out = self._assemble(security, now, row if intraday is None else None, intraday, limits, detail, trading_date)
        if degraded:
            raise _Uncacheable(out)
        return out

    def _assemble(
        self,
        security: Security,
        now: datetime,
        row: DailySummary | None,
        intraday: _Intraday | None,
        limits: PriceLimits | None,
        detail: SecurityDetail | None,
        trading_date: date | None,
    ) -> QuoteOutput:
        holidays = self._holidays
        data: dict[str, Any] = {}
        source: LastPriceSource | None = None
        as_of: datetime | None = None
        state: DataState = "final"
        if trading_date is not None:
            state = bar_state(trading_date, now, holidays)
            as_of = now if state == "in_progress" else datetime.combine(trading_date, dtime(15, 0), tzinfo=VN_TZ)
        if intraday is not None:
            source = "intraday_bar"
            as_of = intraday.as_of
            data.update(
                last_price=intraday.last, open=intraday.open, high=intraday.high, low=intraday.low, matched_volume=intraday.volume
            )
        elif row is not None:
            source = "daily_summary" if row.close is not None else None
            data.update(
                last_price=row.close,
                open=row.open,
                high=row.high,
                low=row.low,
                matched_volume=row.matched_volume,
                matched_value_vnd=row.matched_value_vnd,
                put_through_volume=row.put_through_volume,
                put_through_value_vnd=row.put_through_value_vnd,
                foreign_buy_volume=row.foreign_buy_volume,
                foreign_sell_volume=row.foreign_sell_volume,
                foreign_net_volume=_diff(row.foreign_buy_volume, row.foreign_sell_volume),
                foreign_buy_value_vnd=row.foreign_buy_value_vnd,
                foreign_sell_value_vnd=row.foreign_sell_value_vnd,
                foreign_net_value_vnd=_diff(row.foreign_buy_value_vnd, row.foreign_sell_value_vnd),
                foreign_room_remaining=row.foreign_room_remaining,
            )

        last = data.get("last_price")
        reference = limits.reference if limits else None
        change = row.price_change if row is not None else None
        change_pct = row.price_change_pct if row is not None else None
        if last is not None and reference:
            if change is None:
                change = round(last - reference, 6)
            if change_pct is None:
                change_pct = round(change / reference * 100, 4)

        listed = detail.listed_shares if detail else None
        market_cap = round(listed * last * VND_PER_THOUSAND) if listed and last is not None else None
        return QuoteOutput(
            symbol=security.symbol,
            exchange=security.exchange,  # type: ignore[arg-type]
            name_vi=(security.name_vi or (detail.name_vi if detail else None) or None),
            trading_date=trading_date,
            data_state=state,
            last_price_source=source,
            reference_price=reference,
            ceiling_price=limits.ceiling if limits else None,
            floor_price=limits.floor if limits else None,
            change=change,
            change_pct=change_pct,
            listed_shares=listed,
            market_cap_vnd=market_cap,
            icb_industry=detail.icb_name if detail else None,
            source=SOURCE,  # type: ignore[arg-type]
            fetched_at=now,
            data_as_of=as_of,
            **data,
        )
