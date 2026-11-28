"""Sự kiện doanh nghiệp (`get_corporate_actions`): cổ tức, cổ phiếu thưởng, quyền mua, ĐHĐCĐ, niêm yết bổ sung.

Nguồn SSI `data-corporateActions`. Hành vi thật của SSI (docs/plans/ssi-data-fields.md):

- Bộ lọc ngày áp dụng cho ngày không hưởng quyền; sự kiện không có ngày này thì áp dụng cho `issueDate`.
- SSI không có trường mã loại (loại suy từ tiêu đề trong `ssi.py`), không có giá thực hiện quyền mua và
  không có nội dung mô tả. Số tiền cổ tức chỉ lấy từ tiêu đề của cổ tức bằng tiền.

Service tự chia khoảng ngày thành các đoạn 5 ngày và gọi `fetch` cho từng đoạn (qua `asyncio.to_thread`,
dưới semaphore `settings.ssi_concurrency`) để cache theo đoạn: đoạn hoàn toàn trong quá khứ giữ lâu,
đoạn có hôm nay hoặc tương lai giữ ngắn vì SSI còn có thể công bố thêm.
"""

from __future__ import annotations

import asyncio
import time
from datetime import date, datetime, timedelta
from typing import Callable, Literal

from pydantic import BaseModel, Field

from vnstock_mcp.infra.cache import AsyncTtlCache
from vnstock_mcp.core.config import Settings
from vnstock_mcp.core.errors import InvalidInput, InvalidRange, RangeTooLarge
from vnstock_mcp.services.prices import PriceService
from vnstock_mcp.infra.ssi import CORPORATE_EVENT_TYPES, VN_TZ, CorporateAction, fetch_corporate_actions

EventType = Literal["cash_dividend", "stock_dividend", "bonus_shares", "rights_issue", "shareholder_meeting", "additional_listing", "other"]
Exchange = Literal["HOSE", "HNX", "UPCOM"]

SEGMENT_DAYS = 5  # SSI chỉ cho khoảng tối đa 5 ngày mỗi lời gọi
MAX_DAYS_WITH_SYMBOL = 120  # 24 đoạn
MAX_DAYS_MARKET_WIDE = 14  # 3 đoạn
# SSI trả 429 cho corporateActions khi gọi song song (đo ngày 2026-11-27: ssi_concurrency=2 đã lỗi, 1 chạy ổn,
# khoảng 1,2 giây mỗi đoạn). Vì vậy các đoạn được gọi tuần tự và cửa sổ mặc định thu hẹp để một lần gọi không quá ~11 giây.
SSI_CONCURRENCY = 1
DEFAULT_DAYS_BACK = 14
DEFAULT_DAYS_AHEAD = 30
# Khi không có `symbol` mà cũng không đưa ngày: cửa sổ mặc định có symbol vượt giới hạn 14 ngày, nên thu hẹp lại.
MARKET_WIDE_DEFAULT_BACK = 3
MARKET_WIDE_DEFAULT_AHEAD = 10
TTL_PAST = 6 * 3600.0
TTL_LIVE = 30 * 60.0

PRICE_AFFECTING_TYPES = frozenset({"cash_dividend", "stock_dividend", "bonus_shares", "rights_issue"})
# `issue_date` là ngày thanh toán/phát hành với các loại này; với loại còn lại nó là ngày công bố/niêm yết.
_PAYMENT_DATE_TYPES = PRICE_AFFECTING_TYPES

TOOL_DESCRIPTION = """Tra cứu sự kiện doanh nghiệp: cổ tức tiền, cổ tức cổ phiếu, cổ phiếu thưởng, quyền mua (phát hành cho cổ đông hiện hữu), họp ĐHĐCĐ, niêm yết bổ sung và các thông tin khác. Nguồn SSI.

Khi nào dùng: (1) trước khi kết luận một phiên giảm mạnh là do tin xấu, vì ngày giao dịch không hưởng quyền (ex_date) làm giá giảm cơ học; (2) trước khi so sánh giá nhiều phiên liền nhau quanh ex_date; (3) xem mã sắp có cổ tức, quyền mua hay ĐHĐCĐ nào.

Lưu ý về giá lịch sử: nến 1D/1W/1M của cổ phiếu và ETF từ get_price_history đã điều chỉnh lùi theo quyền (adjustment_status="adjusted": giá trước ex_date đã nhân hệ số, nên không có khoảng giảm cơ học và giá cũ nhỏ hơn giá niêm yết lúc đó), còn nến trong ngày (1m đến 1H) chưa điều chỉnh (adjustment_status="unadjusted") nên quanh ex_date giá có thể giảm (hoặc tăng nếu gộp cổ phiếu) mà không do cung cầu. Các sự kiện có affects_price_history=true (cash_dividend, stock_dividend, bonus_shares, rights_issue) là những sự kiện cần kiểm tra trước khi kết luận. Mức giảm cơ học xấp xỉ cổ tức tiền mỗi cổ phiếu (cash_per_share_vnd, đơn vị VND, không phải nghìn VND).

Đầu vào:
- symbol (tùy chọn): mã chứng khoán. Có symbol thì tối đa 120 ngày; không có thì xem cả thị trường và tối đa 14 ngày. exchange (HOSE, HNX, UPCOM) giúp phân biệt mã trùng sàn khi có symbol, hoặc lọc kết quả theo sàn khi không có symbol.
- start_date, end_date (YYYY-MM-DD, tùy chọn, tính cả hai đầu). Mặc định có symbol: từ 14 ngày trước đến 30 ngày sau hôm nay (để thấy cả sự kiện sắp tới); không có symbol: từ 3 ngày trước đến 10 ngày sau hôm nay. Vượt giới hạn trả RANGE_TOO_LARGE kèm details.max_days.
- event_types (tùy chọn): lọc theo cash_dividend, stock_dividend, bonus_shares, rights_issue, shareholder_meeting, additional_listing, other. Loại do hệ thống suy ra từ tiêu đề sự kiện vì SSI không có trường loại; tiêu đề không nhận diện được thì là other (ví dụ báo cáo tài chính, giao dịch nội bộ).

Quan trọng về bộ lọc ngày: SSI lọc theo ngày giao dịch không hưởng quyền (ex_date); sự kiện không có ex_date (họp ĐHĐCĐ, niêm yết bổ sung, thông tin khác) thì lọc theo ngày công bố/niêm yết (announcement_date). Một cổ tức có ex_date nằm trong khoảng được trả về dù ngày thanh toán nằm ngoài khoảng; ngược lại cổ tức có ex_date ngoài khoảng không xuất hiện dù ngày chốt hay ngày thanh toán nằm trong khoảng.

Đầu ra: items sắp theo ex_date tăng dần (sự kiện không có ex_date xếp cuối). Mỗi item: symbol, exchange, event_type, title (nguyên văn từ SSI), ex_date (ngày không hưởng quyền), record_date (ngày đăng ký cuối cùng), payment_date (ngày thanh toán/phát hành, chỉ có với cổ tức, thưởng, quyền mua), announcement_date (ngày công bố, chỉ với loại còn lại), ratio (chuỗi gốc của SSI, có thể là "10:1" hoặc số thập phân khó diễn giải như "0.9775" với cổ tức tiền, đừng tự suy ra tỷ lệ từ đó), cash_per_share_vnd (chỉ cổ tức tiền, đọc từ tiêu đề; null nếu không đọc được), affects_price_history. exercise_price và description luôn null vì SSI không cung cấp giá thực hiện quyền mua hay nội dung chi tiết; muốn biết hãy đọc title.

Dữ liệu chỉ là thông tin công bố tại thời điểm fetched_at; SSI có thể bổ sung hoặc đổi ngày sau đó. Tool này không phải lời khuyên đầu tư."""


class CorporateActionItem(BaseModel):
    symbol: str
    exchange: str | None = Field(None, description="Sàn theo SSI (HOSE, HNX, UPCOM); null nếu SSI không trả.")
    event_type: EventType = Field(description="Suy ra từ tiêu đề vì SSI không có trường loại; không nhận diện được thì other.")
    title: str = Field(description="Tiêu đề nguyên văn từ SSI.")
    ex_date: str | None = Field(None, description="YYYY-MM-DD, ngày giao dịch không hưởng quyền. Null với sự kiện không có ngày này.")
    record_date: str | None = Field(None, description="YYYY-MM-DD, ngày đăng ký cuối cùng.")
    payment_date: str | None = Field(
        None, description="YYYY-MM-DD, ngày thanh toán/phát hành. Chỉ có với cash_dividend, stock_dividend, bonus_shares, rights_issue."
    )
    announcement_date: str | None = Field(
        None, description="YYYY-MM-DD, ngày công bố/niêm yết. Chỉ có với shareholder_meeting, additional_listing, other."
    )
    ratio: str | None = Field(None, description="Chuỗi gốc của SSI (ví dụ '10:1' hoặc '0.9775'); không có chuẩn thống nhất, đừng tự suy diễn.")
    cash_per_share_vnd: int | None = Field(None, description="Cổ tức tiền mỗi cổ phiếu, VND (không phải nghìn VND). Chỉ cash_dividend, đọc từ tiêu đề.")
    exercise_price: float | None = Field(
        None, description="Luôn null: SSI không trả giá thực hiện quyền mua. Giữ trường để đầu ra ổn định nếu nguồn bổ sung sau này."
    )
    description: str | None = Field(None, description="Luôn null: SSI không trả nội dung chi tiết. Đọc title.")
    affects_price_history: bool = Field(
        description="True với cash_dividend, stock_dividend, bonus_shares, rights_issue: giá quanh ex_date có thể thay đổi cơ học."
    )


class CorporateActionsOutput(BaseModel):
    items: list[CorporateActionItem]
    range_start: str = Field(description="YYYY-MM-DD, đầu khoảng đã tra cứu (sau khi áp mặc định).")
    range_end: str = Field(description="YYYY-MM-DD, cuối khoảng đã tra cứu.")
    source: Literal["ssi"]
    fetched_at: datetime


def split_segments(start: date, end: date, size: int = SEGMENT_DAYS) -> list[tuple[date, date]]:
    """Chia [start, end] (gồm hai đầu) thành các đoạn liên tiếp tối đa `size` ngày."""
    out: list[tuple[date, date]] = []
    cur = start
    while cur <= end:
        seg_end = min(cur + timedelta(days=size - 1), end)
        out.append((cur, seg_end))
        cur = seg_end + timedelta(days=1)
    return out


Fetch = Callable[[str | None, date, date], list[CorporateAction]]


class CorporateActionService:
    def __init__(
        self,
        prices: PriceService,
        settings: Settings,
        *,
        fetch: Fetch = fetch_corporate_actions,
        clock: Callable[[], float] = time.monotonic,
        now: Callable[[], datetime] = lambda: datetime.now(VN_TZ),
        ttl_past: float = TTL_PAST,
        ttl_live: float = TTL_LIVE,
    ) -> None:
        self.prices = prices
        self.settings = settings
        self._fetch = fetch
        self._now = now
        self._ttl_past = ttl_past
        self._ttl_live = ttl_live
        self._sem = asyncio.Semaphore(SSI_CONCURRENCY)
        self._cache: AsyncTtlCache[tuple[str | None, date, date], tuple[CorporateAction, ...]] = AsyncTtlCache(max_entries=512, clock=clock)

    async def get(
        self,
        symbol: str | None = None,
        exchange: str | None = None,
        start_date: date | None = None,
        end_date: date | None = None,
        event_types: list[str] | None = None,
    ) -> CorporateActionsOutput:
        wanted = self._validate_event_types(event_types)
        exchange = self._validate_exchange(exchange)
        now = self._now()
        today = now.astimezone(VN_TZ).date() if now.tzinfo else now.date()
        has_symbol = bool(symbol and symbol.strip())
        start, end = self._resolve_range(start_date, end_date, today, has_symbol)

        fetch_symbol: str | None = None
        if has_symbol:
            security = await self.prices.resolve(symbol, exchange)  # type: ignore[arg-type]
            fetch_symbol = security.symbol

        segments = split_segments(start, end)
        results = await asyncio.gather(*(self._segment(fetch_symbol, s, e, today) for s, e in segments), return_exceptions=True)
        for r in results:
            if isinstance(r, BaseException):
                raise r

        seen: set[tuple[str, str, date | None, str]] = set()
        rows: list[CorporateAction] = []
        for r in results:
            for a in r:  # type: ignore[union-attr]
                if fetch_symbol and a.symbol != fetch_symbol:
                    continue
                if not fetch_symbol and exchange and a.exchange != exchange:
                    continue
                if wanted and a.event_type not in wanted:
                    continue
                key = (a.symbol, a.event_type, a.ex_date, a.title)
                if key in seen:
                    continue
                seen.add(key)
                rows.append(a)
        rows.sort(key=lambda a: (a.ex_date is None, a.ex_date or date.min, a.symbol, a.title))
        return CorporateActionsOutput(
            items=[_to_item(a) for a in rows],
            range_start=start.isoformat(),
            range_end=end.isoformat(),
            source="ssi",
            fetched_at=now,
        )

    async def _segment(self, symbol: str | None, start: date, end: date, today: date) -> tuple[CorporateAction, ...]:
        # Đoạn hoàn toàn trong quá khứ: SSI hầu như không đổi nữa. Đoạn có hôm nay/tương lai: còn có thể công bố thêm.
        ttl = self._ttl_past if end < today else self._ttl_live

        async def load() -> tuple[CorporateAction, ...]:
            async with self._sem:
                return tuple(await asyncio.to_thread(self._fetch, symbol, start, end))

        return await self._cache.get((symbol, start, end), load, ttl)

    @staticmethod
    def _validate_event_types(event_types: list[str] | None) -> frozenset[str]:
        if not event_types:
            return frozenset()
        unknown = sorted({t for t in event_types if t not in CORPORATE_EVENT_TYPES})
        if unknown:
            raise InvalidInput(
                f"Loại sự kiện không hợp lệ: {', '.join(unknown)}.",
                details={"invalid": unknown, "allowed": list(CORPORATE_EVENT_TYPES)},
            )
        return frozenset(event_types)

    @staticmethod
    def _validate_exchange(exchange: str | None) -> str | None:
        if exchange is None or not exchange.strip():
            return None
        ex = exchange.strip().upper()
        if ex not in ("HOSE", "HNX", "UPCOM"):
            raise InvalidInput(f"Sàn không hợp lệ: {exchange}.", details={"allowed": ["HOSE", "HNX", "UPCOM"]})
        return ex

    @staticmethod
    def _resolve_range(start: date | None, end: date | None, today: date, has_symbol: bool) -> tuple[date, date]:
        max_days = MAX_DAYS_WITH_SYMBOL if has_symbol else MAX_DAYS_MARKET_WIDE
        back, ahead = (DEFAULT_DAYS_BACK, DEFAULT_DAYS_AHEAD) if has_symbol else (MARKET_WIDE_DEFAULT_BACK, MARKET_WIDE_DEFAULT_AHEAD)
        span = back + ahead + 1
        if start is None and end is None:
            start, end = today - timedelta(days=back), today + timedelta(days=ahead)
        elif end is None:
            end = start + timedelta(days=span - 1)  # type: ignore[operator]
        elif start is None:
            start = end - timedelta(days=span - 1)
        if end < start:  # type: ignore[operator]
            raise InvalidRange("end_date phải không nhỏ hơn start_date.", details={"start_date": start.isoformat(), "end_date": end.isoformat()})  # type: ignore[union-attr]
        days = (end - start).days + 1  # type: ignore[operator]
        if days > max_days:
            scope = "một mã" if has_symbol else "cả thị trường (không có symbol)"
            raise RangeTooLarge(
                f"Khoảng {days} ngày vượt giới hạn {max_days} ngày cho {scope}.",
                details={"max_days": max_days, "requested_days": days, "with_symbol": has_symbol},
            )
        return start, end  # type: ignore[return-value]


def _iso(d: date | None) -> str | None:
    return d.isoformat() if d else None


def _to_item(a: CorporateAction) -> CorporateActionItem:
    pays = a.event_type in _PAYMENT_DATE_TYPES
    return CorporateActionItem(
        symbol=a.symbol,
        exchange=a.exchange,
        event_type=a.event_type,  # type: ignore[arg-type]
        title=a.title,
        ex_date=_iso(a.ex_date),
        record_date=_iso(a.record_date),
        payment_date=_iso(a.issue_date) if pays else None,
        announcement_date=None if pays else _iso(a.issue_date),
        ratio=a.ratio,
        cash_per_share_vnd=a.cash_per_share_vnd if a.event_type == "cash_dividend" else None,
        exercise_price=None,
        description=None,
        affects_price_history=a.event_type in PRICE_AFFECTING_TYPES,
    )
