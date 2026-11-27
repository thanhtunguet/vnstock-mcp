#!/usr/bin/env python
"""Nghiệm thu WP8 phần phụ thuộc giờ giao dịch, chạy bằng khóa SSI thật trên máy local (không cần PostgreSQL).

Chạy từ thư mục gốc: ./.venv/bin/python scripts/wp8_acceptance.py [MÃ ...]   (mặc định FPT)
Chạy vào các mốc 10:00, 12:00, 14:40 và 16:00 của một ngày giao dịch rồi ghi kết quả vào mô tả PR. Mỗi lần chạy:
  1. so `get_market_session` với giờ thật;
  2. hỏi SSI trực tiếp xem `summary` đã có dòng của hôm nay chưa (WP0 câu 2) và `get_quote` chọn nguồn giá nào;
  3. kiểm tra `data_state` của quote, tổng quan thị trường và chỉ báo cùng với phiên.
In ra PASS/FAIL/INFO; thoát với mã 1 nếu có FAIL. Cảnh báo: SSI chỉ cho một phiên mỗi khóa, đừng chạy khi server thật dùng cùng khóa.
"""

from __future__ import annotations

import asyncio
import sys
from datetime import date, datetime

from vnstock_mcp import ssi
from vnstock_mcp.config import Settings
from vnstock_mcp.corporate_actions import CorporateActionService
from vnstock_mcp.errors import AmbiguousSymbol, UnknownSymbol
from vnstock_mcp.indicator_service import IndicatorService
from vnstock_mcp.market_calendar import bar_state, market_session_snapshot
from vnstock_mcp.market_overview import MarketOverviewService
from vnstock_mcp.normalize import normalize_symbol
from vnstock_mcp.prices import PriceService, Security
from vnstock_mcp.quotes import QuoteService

failures = 0


def report(ok: bool | None, label: str, detail: str = "") -> None:
    global failures
    tag = "INFO" if ok is None else ("PASS" if ok else "FAIL")
    failures += tag == "FAIL"
    print(f"[{tag}] {label}" + (f": {detail}" if detail else ""), flush=True)


class MemoryPrices(PriceService):
    """PriceService dùng danh mục SSI trong bộ nhớ thay vì bảng `securities`."""

    def __init__(self, settings: Settings) -> None:
        super().__init__(None, settings)  # type: ignore[arg-type]
        self.catalog: dict[str, list[Security]] = {}
        for rows in ssi.fetch_catalog().values():
            for r in rows:
                self.catalog.setdefault(r.symbol, []).append(Security(r.exchange, r.symbol, r.name_vi, r.name_en, r.instrument_type))

    async def resolve(self, symbol: str, exchange: str | None = None) -> Security:
        rows = [s for s in self.catalog.get(normalize_symbol(symbol), []) if exchange in (None, s.exchange)]
        if not rows:
            raise UnknownSymbol(f"Không tìm thấy mã '{symbol}'.")
        if len(rows) > 1:
            raise AmbiguousSymbol("Mã có trên nhiều sàn.", details={"candidates": [r.exchange for r in rows]})
        return rows[0]


async def main(symbols: list[str]) -> None:
    settings = Settings(_env_file=None)
    prices = MemoryPrices(settings)
    now = datetime.now(ssi.VN_TZ)
    today = now.date()
    snap = market_session_snapshot(now, None, settings.market_extra_holidays)
    print(f"Giờ máy: {now:%Y-%m-%d %H:%M:%S %a}")
    for e in snap.exchanges:
        print(f"  {e.exchange}: {e.phase} ({e.phase_label_vi}) -> {e.next_phase} lúc {e.next_phase_starts_at:%m-%d %H:%M}")
    in_session = snap.is_trading_day and 9 <= now.hour < 15
    report(None, "Phiên hiện tại do get_market_session báo, đối chiếu bằng mắt với bảng giá", ", ".join(f"{e.exchange}={e.phase}" for e in snap.exchanges))
    if snap.is_trading_day and now.hour == 12:
        report(all(e.phase == "lunch_break" and e.next_phase_starts_at.hour == 13 for e in snap.exchanges), "nghỉ trưa, phiên kế tiếp lúc 13:00")
    report(snap.today_bar_state == ("in_progress" if snap.is_trading_day and now.hour < 15 else "final"), "today_bar_state", snap.today_bar_state)

    quotes = QuoteService(prices, settings)
    for sym in symbols:
        print(f"\n== {sym}")
        rows = await asyncio.to_thread(ssi.fetch_daily_summary, sym, date.fromordinal(today.toordinal() - 7), today)
        has_today = any(r.trading_date == today for r in rows)
        report(None, "WP0 câu 2: summary đã có dòng hôm nay?", f"{has_today} (dòng mới nhất {rows[-1].trading_date if rows else None}); giờ {now:%H:%M}")
        q = await quotes.get(sym)
        want = bar_state(q.trading_date, now) if q.trading_date else "final"
        report(q.data_state == want, "quote.data_state", f"{q.data_state}, trading_date={q.trading_date}, nguồn giá={q.last_price_source}")
        report(None, "quote giá", f"last={q.last_price} tham chiếu={q.reference_price} trần={q.ceiling_price} sàn={q.floor_price} KL={q.matched_volume}")
        if in_session and not has_today:
            report(q.last_price_source == "intraday_bar", "trong phiên mà summary chưa có hôm nay thì dùng nến 1m", str(q.last_price_source))
        if in_session and has_today:
            report(q.last_price_source == "daily_summary", "trong phiên summary đã có dòng hôm nay thì dùng daily_summary", str(q.last_price_source))
        if q.reference_price and q.ceiling_price and q.floor_price:
            report(q.floor_price <= q.reference_price <= q.ceiling_price, "sàn <= tham chiếu <= trần")
        ind = await IndicatorService(prices, extra_holidays=settings.market_extra_holidays).compute(sym, None, "1D", lookback=1)
        report(ind.last_bar_state == want or ind.last_bar_state is None, "compute_indicators.last_bar_state", str(ind.last_bar_state))
        print("  cảnh báo:", ind.warnings or "không")

    ov = await MarketOverviewService(settings).overview(days=1)
    day = ov.indices[0].days[-1] if ov.indices[0].days else None
    report(day is not None, "get_market_overview có dữ liệu", f"{ov.trading_date} data_state={day.data_state if day else None} VNINDEX={day.value if day else None}")
    if day:
        report(day.data_state == bar_state(day.trading_date, now), "overview.data_state theo phiên", day.data_state)
    ca = await CorporateActionService(prices, settings).get(symbols[0], None, today, today)
    report(None, f"get_corporate_actions {symbols[0]} hôm nay", f"{len(ca.items)} sự kiện")


if __name__ == "__main__":
    asyncio.run(main([normalize_symbol(s) for s in sys.argv[1:]] or ["FPT"]))
    print(f"\nFAIL: {failures}")
    sys.exit(1 if failures else 0)
