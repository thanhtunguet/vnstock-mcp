"""`get_market_overview`: điểm số, thanh khoản, độ rộng, khối ngoại và tự doanh của các chỉ số.

Nguồn là SSI `index_summary` (điểm, thanh khoản, độ rộng) và `index_flows` (khối ngoại, tự doanh) cho từng cặp
(chỉ số, ngày). Hai thao tác trả cùng bộ trường nhưng riêng `UPCOMINDEX` chỉ có dòng tiền thật ở `index_flows`,
nên khối ngoại/tự doanh luôn lấy từ `index_flows`. Chi tiết trường: `docs/plans/ssi-data-fields.md`.

Quy tắc ngày:

- Mặc định `trading_date` là phiên gần nhất kể cả phiên hôm nay đang chạy: hôm nay nếu là ngày giao dịch và đã
  qua 09:00, ngược lại là ngày giao dịch trước đó.
- `trading_date` tương lai: `INVALID_RANGE`. Hôm nay nhưng trước 09:00: `INVALID_RANGE` (phiên chưa bắt đầu).
  Ngày không phải ngày giao dịch (cuối tuần, ngày lễ): `INVALID_INPUT` kèm `details.previous_trading_day`.
- `days` ngày giao dịch kết thúc ở `trading_date` (bỏ cuối tuần/ngày lễ), trả theo thứ tự thời gian tăng dần.
- Ngày mà SSI không có dữ liệu cho cả hai thao tác bị bỏ khỏi `days[]` và liệt kê ở `missing_dates`.
- Một chỉ số lỗi (`DomainError`) thì chỉ số đó có `error` và không có `days`; tất cả đều lỗi thì raise `SsiUnavailable`.
"""

from __future__ import annotations

import asyncio
import time
from datetime import date, datetime, time as dtime
from typing import Any, Callable, Literal

from pydantic import BaseModel, Field

from vnstock_mcp.infra.cache import AsyncTtlCache
from vnstock_mcp.core.config import Settings
from vnstock_mcp.core.errors import DomainError, InvalidInput, InvalidRange, SsiUnavailable
from vnstock_mcp.services.market_calendar import bar_state, is_trading_day, phase_at, previous_trading_day
from vnstock_mcp.core.normalize import normalize_symbol
from vnstock_mcp.infra.ssi import VN_TZ, IndexDay, IndexFlows, IndexInfo, fetch_index_flows, fetch_index_list, fetch_index_summary

SOURCE = "ssi"
DEFAULT_INDICES: tuple[str, ...] = ("VNINDEX", "VN30", "HNXINDEX", "UPCOMINDEX")
MAX_INDICES = 6
MAX_DAYS = 10
SESSION_START = dtime(9, 0)
INDEX_LIST_TTL = 24 * 3600

TOOL_DESCRIPTION = """Tổng quan thị trường theo chỉ số: điểm số, thay đổi, thanh khoản, độ rộng, khối ngoại và tự doanh. \
Dùng để trả lời "VNINDEX, VN30, HNX, UPCoM hôm nay thế nào?" hoặc xem diễn biến vài phiên gần nhất. \
Muốn xem giá của một mã cụ thể thì dùng get_quote; muốn xem phiên đang chạy hay hôm nay có giao dịch không thì dùng get_market_session; \
muốn lịch sử điểm số theo nến thì dùng get_price_history.

Tham số: indices (tùy chọn, tối đa 6 mã; mặc định VNINDEX, VN30, HNXINDEX, UPCOMINDEX; không phân biệt hoa thường; mã không có sẽ báo lỗi \
INVALID_INPUT kèm danh sách mã hợp lệ trong details.available); trading_date (YYYY-MM-DD, tùy chọn; mặc định là phiên gần nhất, kể cả phiên hôm nay \
đang chạy sau 09:00; phải là ngày giao dịch, không ở tương lai); days (1-10, mặc định 1: số phiên giao dịch kết thúc ở trading_date, \
bỏ qua cuối tuần và ngày lễ, trả theo thứ tự thời gian tăng dần).

Kết quả: mỗi chỉ số có days[] với value (điểm), change (điểm), change_pct (%), total_volume (cổ phiếu, khớp lệnh và thỏa thuận), \
total_value_vnd (đồng, nguyên), advances/declines/unchanged/ceiling_count/floor_count (số mã), foreign_buy_volume/foreign_sell_volume/foreign_net_volume \
(cổ phiếu), foreign_net_value_vnd và proprietary_net_value_vnd (đồng; dương là mua ròng). data_state là final khi phiên đã chốt \
(sau 15:00) và in_progress khi đang chạy: số liệu in_progress còn thay đổi và được cache 60 giây. Ngày SSI chưa có dữ liệu nằm ở missing_dates. \
Một chỉ số lỗi thì chỉ số đó có error, các chỉ số khác vẫn trả bình thường.

SSI không cung cấp, nên các trường sau là null chứ không phải 0: (1) độ rộng (advances, declines, unchanged, ceiling_count, floor_count) \
chỉ có thật với VNINDEX; HNXINDEX, UPCOMINDEX, VN30 và các rổ khác trả null. (2) foreign_buy_value_vnd và foreign_sell_value_vnd luôn null vì \
SSI không trả giá trị mua/bán của khối ngoại theo chỉ số; chỉ có giá trị ròng (foreign_net_value_vnd) và khối lượng. \
(3) Số liệu tự doanh (proprietary_net_value_vnd) đôi khi chậm cập nhật nên có thể null ở phiên mới nhất, kể cả sau 15:00; \
khối ngoại cũng null khi SSI chưa có số. Đơn vị điểm: value_unit = "point"."""


class SessionBrief(BaseModel):
    phase: str = Field(description="Phiên hiện tại của HOSE (ví dụ continuous, closed, non_trading_day).")
    is_trading_day: bool = Field(description="Hôm nay (giờ Việt Nam) có phải ngày giao dịch không.")


class IndexDayOut(BaseModel):
    trading_date: date
    data_state: Literal["final", "in_progress"] = Field(description="final: phiên đã chốt (sau 15:00); in_progress: đang chạy, số liệu còn đổi.")
    value: float | None = Field(None, description="Điểm số.")
    change: float | None = Field(None, description="Thay đổi so với phiên trước (điểm).")
    change_pct: float | None = Field(None, description="Thay đổi so với phiên trước (%).")
    total_volume: int | None = Field(None, description="Khối lượng khớp lệnh và thỏa thuận (cổ phiếu).")
    total_value_vnd: int | None = Field(None, description="Giá trị khớp lệnh và thỏa thuận (VND, nguyên).")
    advances: int | None = Field(None, description="Số mã tăng; null nếu SSI không cung cấp (chỉ có thật với VNINDEX).")
    declines: int | None = None
    unchanged: int | None = None
    ceiling_count: int | None = None
    floor_count: int | None = None
    foreign_buy_volume: int | None = None
    foreign_sell_volume: int | None = None
    foreign_net_volume: int | None = None
    foreign_buy_value_vnd: None = Field(None, description="Luôn null: SSI không trả giá trị mua của khối ngoại theo chỉ số.")
    foreign_sell_value_vnd: None = Field(None, description="Luôn null: SSI không trả giá trị bán của khối ngoại theo chỉ số.")
    foreign_net_value_vnd: int | None = Field(None, description="Khối ngoại mua ròng (VND); âm là bán ròng.")
    proprietary_net_value_vnd: int | None = Field(None, description="Tự doanh mua ròng (VND); null khi SSI chưa cập nhật.")


class IndexErrorOut(BaseModel):
    code: str
    message: str


class IndexOverview(BaseModel):
    code: str
    name: str
    board: str
    value_unit: Literal["point"] = "point"
    days: list[IndexDayOut] = Field(default_factory=list)
    missing_dates: list[date] = Field(default_factory=list, description="Ngày giao dịch SSI không trả dữ liệu.")
    error: IndexErrorOut | None = Field(None, description="Có khi chỉ số này lỗi; khi đó days rỗng.")


class MarketOverviewOutput(BaseModel):
    source: Literal["ssi"] = "ssi"
    session: SessionBrief
    trading_date: date = Field(description="Ngày giao dịch cuối của khoảng được hỏi.")
    trading_dates: list[date] = Field(description="Các ngày giao dịch được hỏi, tăng dần.")
    indices: list[IndexOverview]
    fetched_at: datetime = Field(description="Thời điểm lấy số liệu cũ nhất trong kết quả (có thể từ cache).")
    data_as_of: datetime | None = Field(
        None, description="Thời điểm của số liệu mới nhất: 15:00 của phiên đã chốt, hoặc thời điểm lấy nếu phiên đang chạy; null nếu không có dữ liệu."
    )


Entry = tuple[Any, datetime]  # (kết quả của fetcher, thời điểm lấy)


class MarketOverviewService:
    def __init__(
        self,
        settings: Settings,
        *,
        fetch_summary: Callable[[str, date], IndexDay | None] = fetch_index_summary,
        fetch_flows: Callable[[str, date], IndexFlows | None] = fetch_index_flows,
        fetch_list: Callable[[], list[IndexInfo]] = fetch_index_list,
        clock: Callable[[], float] = time.monotonic,
        now: Callable[[], datetime] = lambda: datetime.now(VN_TZ),
        ttl_final: float = 24 * 3600,
        ttl_live: float = 60,
    ) -> None:
        self.settings = settings
        self._fetch_summary = fetch_summary
        self._fetch_flows = fetch_flows
        self._fetch_list = fetch_list
        self._now = now
        self._ttl_final = ttl_final
        self._ttl_live = ttl_live
        self._cache: AsyncTtlCache[tuple, Entry] = AsyncTtlCache(max_entries=512, clock=clock)
        self._sem = asyncio.Semaphore(settings.ssi_concurrency)

    # --- đầu vào -------------------------------------------------------------------------------

    def _extra(self) -> list[date]:
        return list(self.settings.market_extra_holidays)

    def _resolve_dates(self, trading_date: date | str | None, days: int, now: datetime) -> list[date]:
        if isinstance(days, bool) or not isinstance(days, int) or not 1 <= days <= MAX_DAYS:
            raise InvalidInput(f"days phải là số nguyên từ 1 đến {MAX_DAYS}.", details={"days": days, "max_days": MAX_DAYS})
        extra = self._extra()
        today = now.date()
        if isinstance(trading_date, str):
            try:
                trading_date = date.fromisoformat(trading_date.strip())
            except ValueError:
                raise InvalidInput("trading_date phải có dạng YYYY-MM-DD.", details={"trading_date": trading_date}) from None
        started = is_trading_day(today, extra) and now.time() >= SESSION_START
        if trading_date is None:
            end = today if started else previous_trading_day(today, 1, extra)
        else:
            if trading_date > today or (trading_date == today and not started and is_trading_day(today, extra)):
                raise InvalidRange(
                    "trading_date nằm ở tương lai hoặc phiên chưa bắt đầu.", details={"trading_date": trading_date.isoformat(), "today": today.isoformat()}
                )
            if not is_trading_day(trading_date, extra):
                raise InvalidInput(
                    f"{trading_date.isoformat()} không phải ngày giao dịch.",
                    details={"trading_date": trading_date.isoformat(), "previous_trading_day": previous_trading_day(trading_date, 1, extra).isoformat()},
                )
            end = trading_date
        dates = [end]
        while len(dates) < days:
            dates.append(previous_trading_day(dates[-1], 1, extra))
        return dates[::-1]

    async def _catalog(self) -> dict[str, IndexInfo]:
        async def load() -> Entry:
            async with self._sem:
                rows = await asyncio.to_thread(self._fetch_list)
            return rows, self._now()

        rows, _ = await self._cache.get(("list",), load, INDEX_LIST_TTL)
        return {i.code: i for i in rows}

    def _pick_indices(self, indices: list[str] | None, catalog: dict[str, IndexInfo]) -> list[IndexInfo]:
        if not indices:
            return [catalog.get(c) or IndexInfo(c, c, "") for c in DEFAULT_INDICES]
        codes: list[str] = []
        for raw in indices:
            code = normalize_symbol(raw if isinstance(raw, str) else None)
            if not code:
                raise InvalidInput("Mã chỉ số trống hoặc không hợp lệ.", details={"indices": list(indices)})
            if code not in codes:
                codes.append(code)
        if len(codes) > MAX_INDICES:
            raise InvalidInput(f"Tối đa {MAX_INDICES} chỉ số mỗi lần gọi.", details={"max_indices": MAX_INDICES, "requested": len(codes)})
        unknown = [c for c in codes if c not in catalog]
        if unknown:
            raise InvalidInput(
                f"Không có chỉ số {', '.join(unknown)}.", details={"unknown": unknown, "available": sorted(catalog)}
            )
        return [catalog[c] for c in codes]

    # --- lấy dữ liệu ---------------------------------------------------------------------------

    async def _one(self, kind: str, fn: Callable[[str, date], Any], code: str, day: date, state: str, now: datetime) -> Entry:
        async def load() -> Entry:
            async with self._sem:
                res = await asyncio.to_thread(fn, code, day)
            return res, self._now()

        # Ngày hôm nay dù đã chốt vẫn dùng TTL ngắn: số cuối ngày (nhất là tự doanh) có thể được SSI cập nhật muộn.
        settled = state == "final" and day < now.date()
        return await self._cache.get((kind, code, day), load, self._ttl_final if settled else self._ttl_live)

    async def _day(self, info: IndexInfo, day: date, now: datetime) -> tuple[IndexDayOut | None, datetime]:
        state = bar_state(day, now, self._extra())
        results = await asyncio.gather(
            self._one("summary", self._fetch_summary, info.code, day, state, now),
            self._one("flows", self._fetch_flows, info.code, day, state, now),
            return_exceptions=True,
        )
        for r in results:
            if isinstance(r, BaseException):
                raise r
        (s, s_at), (f, f_at) = results  # type: ignore[misc]
        fetched = min(s_at, f_at)
        if s is None and f is None:
            return None, fetched
        out = IndexDayOut(
            trading_date=day,
            data_state=state,  # type: ignore[arg-type]
            value=s.value if s else None,
            change=s.change if s else None,
            change_pct=s.change_pct if s else None,
            total_volume=s.total_volume if s else None,
            total_value_vnd=s.total_value_vnd if s else None,
            advances=s.advances if s else None,
            declines=s.declines if s else None,
            unchanged=s.unchanged if s else None,
            ceiling_count=s.ceiling_count if s else None,
            floor_count=s.floor_count if s else None,
            foreign_buy_volume=f.foreign_buy_volume if f else None,
            foreign_sell_volume=f.foreign_sell_volume if f else None,
            foreign_net_volume=f.foreign_net_volume if f else None,
            foreign_net_value_vnd=f.foreign_net_value_vnd if f else None,
            proprietary_net_value_vnd=f.proprietary_net_value_vnd if f else None,
        )
        return out, fetched

    async def _index(self, info: IndexInfo, dates: list[date], now: datetime) -> tuple[IndexOverview, list[datetime]]:
        try:
            parts = await asyncio.gather(*(self._day(info, d, now) for d in dates), return_exceptions=True)
            for p in parts:
                if isinstance(p, BaseException):
                    raise p
        except DomainError as exc:
            return IndexOverview(code=info.code, name=info.name, board=info.board, error=IndexErrorOut(code=exc.code, message=exc.message)), []
        days = [p[0] for p in parts if p[0] is not None]  # type: ignore[index]
        missing = [d for d, p in zip(dates, parts) if p[0] is None]  # type: ignore[index]
        fetched = [p[1] for p in parts]  # type: ignore[index]
        return IndexOverview(code=info.code, name=info.name, board=info.board, days=days, missing_dates=missing), fetched

    async def overview(
        self, indices: list[str] | None = None, trading_date: date | str | None = None, days: int = 1
    ) -> MarketOverviewOutput:
        now = self._now().astimezone(VN_TZ)
        dates = self._resolve_dates(trading_date, days, now)
        catalog = await self._catalog()
        picked = self._pick_indices(indices, catalog)
        results = await asyncio.gather(*(self._index(i, dates, now) for i in picked))
        overviews = [r[0] for r in results]
        if all(o.error for o in overviews):
            first = overviews[0].error
            raise SsiUnavailable(
                "SSI không trả được dữ liệu chỉ số nào." + (f" Lỗi đầu tiên: {first.message}" if first else ""),
                details={"errors": {o.code: o.error.model_dump() for o in overviews if o.error}},
            )
        fetched_times = [t for r in results for t in r[1]]
        latest = max((d.trading_date for o in overviews for d in o.days), default=None)
        data_as_of: datetime | None = None
        if latest is not None:
            live = bar_state(latest, now, self._extra()) == "in_progress"
            data_as_of = max(fetched_times) if live else datetime.combine(latest, dtime(15, 0), tzinfo=VN_TZ)
        return MarketOverviewOutput(
            session=SessionBrief(phase=phase_at(now, "HOSE", self._extra()).phase, is_trading_day=is_trading_day(now.date(), self._extra())),
            trading_date=dates[-1],
            trading_dates=dates,
            indices=overviews,
            fetched_at=min(fetched_times) if fetched_times else now,
            data_as_of=data_as_of,
        )
