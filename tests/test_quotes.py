from __future__ import annotations

from datetime import date, datetime, timedelta

import pytest

from vnstock_mcp.core.errors import DomainError, SsiUnavailable, UnsupportedInstrument
from vnstock_mcp.services.prices import PriceResult, Security
from vnstock_mcp.services.quotes import TOOL_DESCRIPTION, QuoteOutput, QuoteService
from vnstock_mcp.infra.ssi import VN_TZ, DailySummary, PriceBar, PriceLimits, PriceSeries, SecurityDetail

FPT = Security("HOSE", "FPT", "Công ty Cổ phần FPT", "FPT Corp", "stock")
FRI = date(2026, 11, 27)  # thứ Sáu, ngày giao dịch
THU = date(2026, 11, 26)


def at(hour: int, minute: int = 0, day: date = FRI) -> datetime:
    return datetime(day.year, day.month, day.day, hour, minute, tzinfo=VN_TZ)


def summary(day: date = FRI, **kw) -> DailySummary:
    base = dict(
        symbol="FPT", trading_date=day, open=44.0, high=45.0, low=43.5, close=44.6, average=44.3,
        price_change=0.6125, price_change_pct=1.39, matched_volume=2_000_000, matched_value_vnd=88_000_000_000,
        put_through_volume=50_000, put_through_value_vnd=2_200_000_000,
        foreign_buy_volume=300_000, foreign_sell_volume=200_000,
        foreign_buy_value_vnd=13_000_000_000, foreign_sell_value_vnd=9_000_000_000, foreign_room_remaining=40_000_000,
    )
    base.update(kw)
    return DailySummary(**base)


def limits_for(day: date = FRI, symbol: str = "FPT") -> dict[str, PriceLimits]:
    return {symbol: PriceLimits(symbol, "HOSE", day, 43.9875, 47.0, 40.9)}


DETAIL = SecurityDetail("FPT", "HOSE", "FPT", "FPT", 100, 1_470_000_000, "9537", "Phần mềm")


class FakePrices:
    def __init__(self, security: Security = FPT, bars: list[PriceBar] | None = None, bars_error: Exception | None = None) -> None:
        self.security = security
        self.bars = bars or []
        self.bars_error = bars_error
        self.get_calls: list[tuple] = []

    async def resolve(self, symbol, exchange=None):
        return self.security

    async def get(self, symbol, exchange, start, end, interval):
        self.get_calls.append((symbol, exchange, start, end, interval))
        if self.bars_error:
            raise self.bars_error
        series = PriceSeries(self.bars, "thousand_vnd", datetime.now(VN_TZ), "unknown")
        return PriceResult(self.security, interval, start, end, series)


class Rig:
    """Service với các fetcher giả, đếm lời gọi, đồng hồ và `now` điều khiển được."""

    def __init__(self, settings, *, rows=None, limits=None, detail=DETAIL, now=None, prices=None, summary_error=None, limits_error=None, detail_error=None):
        self.rows = [summary()] if rows is None else rows
        self.limits = limits_for() if limits is None else limits
        self.detail = detail
        self.summary_error, self.limits_error, self.detail_error = summary_error, limits_error, detail_error
        self.now = now or at(16)
        self.mono = 0.0
        self.calls = {"summary": [], "limits": [], "detail": []}
        self.prices = prices or FakePrices()
        self.service = QuoteService(
            self.prices, settings,
            fetch_summary=self._summary, fetch_limits=self._limits, fetch_detail=self._detail,
            clock=lambda: self.mono, now=lambda: self.now,
        )

    def _summary(self, symbol, start, end):
        self.calls["summary"].append((symbol, start, end))
        if self.summary_error:
            raise self.summary_error
        return self.rows

    def _limits(self, day):
        self.calls["limits"].append(day)
        if self.limits_error:
            raise self.limits_error
        return self.limits

    def _detail(self, symbol):
        self.calls["detail"].append(symbol)
        if self.detail_error:
            raise self.detail_error
        return self.detail

    async def get(self, symbol="FPT", exchange=None) -> QuoteOutput:
        return await self.service.get(symbol, exchange)


async def test_final_session_full_quote(settings):
    rig = Rig(settings)
    q = await rig.get("fpt")
    assert (q.symbol, q.exchange, q.name_vi) == ("FPT", "HOSE", "Công ty Cổ phần FPT")
    assert q.trading_date == FRI and q.data_state == "final" and q.last_price_source == "daily_summary"
    assert (q.reference_price, q.ceiling_price, q.floor_price) == (43.9875, 47.0, 40.9)
    assert (q.open, q.high, q.low, q.last_price) == (44.0, 45.0, 43.5, 44.6)
    assert q.change == 0.6125 and q.change_pct == 1.39  # lấy nguyên từ SSI
    assert (q.matched_volume, q.matched_value_vnd) == (2_000_000, 88_000_000_000)
    assert (q.put_through_volume, q.put_through_value_vnd) == (50_000, 2_200_000_000)
    assert (q.foreign_buy_volume, q.foreign_sell_volume, q.foreign_net_volume) == (300_000, 200_000, 100_000)
    assert q.foreign_net_value_vnd == 4_000_000_000 and q.foreign_room_remaining == 40_000_000
    assert q.listed_shares == 1_470_000_000 and q.icb_industry == "Phần mềm"
    assert q.price_unit == "thousand_vnd" and q.source == "ssi"
    assert q.fetched_at == at(16) and q.data_as_of == at(15)
    assert rig.calls["limits"] == [FRI]
    # khoảng tìm dòng summary là 7 ngày kết thúc hôm nay
    assert rig.calls["summary"] == [("FPT", FRI - timedelta(days=7), FRI)]
    assert rig.prices.get_calls == []  # phiên đã chốt: không cần nến phút


async def test_latest_row_is_used_even_when_ssi_returns_unsorted_rows(settings):
    rows = [summary(THU, close=43.0), summary(FRI, close=44.6), summary(date(2026, 11, 25), close=42.0)]
    q = await Rig(settings, rows=rows).get()
    assert q.trading_date == FRI and q.last_price == 44.6


async def test_in_progress_with_todays_summary_row_does_not_use_bars(settings):
    rig = Rig(settings, now=at(10, 30))
    q = await rig.get()
    assert q.data_state == "in_progress" and q.last_price_source == "daily_summary"
    assert q.data_as_of == at(10, 30)
    assert rig.prices.get_calls == []


def _bars() -> list[PriceBar]:
    def bar(h, m, o, hi, lo, c, v):
        return PriceBar(at(h, m), o, hi, lo, c, v)

    # cố ý không theo thứ tự thời gian, và có một nến của hôm qua phải bị bỏ
    return [
        bar(9, 17, 44.2, 44.8, 44.1, 44.5, 3000),
        bar(9, 16, 44.0, 44.3, 43.9, 44.2, 2000),
        bar(9, 18, 44.5, 44.9, 44.4, 44.7, 5000),
        PriceBar(at(14, 59, THU), 1.0, 99.0, 0.5, 2.0, 777),
    ]


async def test_intraday_fallback_uses_one_minute_bars(settings):
    prices = FakePrices(bars=_bars())
    rig = Rig(settings, rows=[summary(THU, close=43.9875, foreign_room_remaining=1)], limits=limits_for(FRI), now=at(9, 20), prices=prices)
    q = await rig.get()
    assert prices.get_calls == [("FPT", "HOSE", FRI, FRI, "1m")]
    assert q.last_price_source == "intraday_bar" and q.data_state == "in_progress" and q.trading_date == FRI
    assert (q.last_price, q.open, q.high, q.low) == (44.7, 44.0, 44.9, 43.9)
    assert q.matched_volume == 10_000
    assert q.data_as_of == at(9, 18)
    # trần/sàn/tham chiếu theo bảng của hôm nay, thay đổi tính từ giá và tham chiếu
    assert rig.calls["limits"] == [FRI]
    assert (q.reference_price, q.ceiling_price, q.floor_price) == (43.9875, 47.0, 40.9)
    assert q.change == pytest.approx(0.7125) and q.change_pct == pytest.approx(1.6198, abs=1e-4)
    # dòng của hôm qua không được lẫn vào phiên hôm nay
    assert q.matched_value_vnd is None and q.foreign_buy_volume is None and q.foreign_net_volume is None
    assert q.foreign_room_remaining is None and q.put_through_volume is None


async def test_intraday_fallback_when_todays_row_has_no_close(settings):
    row = summary(FRI, close=None, open=None, high=None, low=None, price_change=None, price_change_pct=None)
    prices = FakePrices(bars=_bars())
    q = await Rig(settings, rows=[row], now=at(9, 20), prices=prices).get()
    assert q.last_price_source == "intraday_bar" and q.last_price == 44.7


async def test_intraday_bar_failure_falls_back_to_previous_session_row(settings):
    prices = FakePrices(bars_error=SsiUnavailable("lỗi"))
    rig = Rig(settings, rows=[summary(THU)], limits=limits_for(THU), now=at(10), prices=prices)
    q = await rig.get()
    assert q.trading_date == THU and q.data_state == "final" and q.last_price_source == "daily_summary"
    assert rig.calls["limits"] == [THU]


async def test_no_bars_yet_before_open_keeps_previous_session(settings):
    prices = FakePrices()
    rig = Rig(settings, rows=[summary(THU)], limits=limits_for(THU), now=at(8, 30), prices=prices)
    q = await rig.get()
    assert prices.get_calls == []  # chưa mở cửa: không gọi nến phút
    assert q.trading_date == THU and q.data_state == "final"


async def test_weekend_uses_friday_row_without_intraday(settings):
    sat = date(2026, 11, 28)
    prices = FakePrices()
    q = await Rig(settings, now=at(10, day=sat), prices=prices).get()
    assert prices.get_calls == [] and q.trading_date == FRI and q.data_state == "final"


async def test_no_data_in_lookback_returns_null_object(settings):
    rig = Rig(settings, rows=[])
    q = await rig.get()
    assert q.data_state == "final" and q.trading_date is None and q.last_price_source is None
    numeric = [
        q.reference_price, q.ceiling_price, q.floor_price, q.open, q.high, q.low, q.last_price, q.change, q.change_pct,
        q.matched_volume, q.matched_value_vnd, q.foreign_net_volume, q.foreign_room_remaining, q.market_cap_vnd, q.data_as_of,
    ]
    assert all(v is None for v in numeric)
    assert q.listed_shares == 1_470_000_000 and q.icb_industry == "Phần mềm"  # chi tiết mã vẫn có
    assert rig.calls["limits"] == []


@pytest.mark.parametrize("kind", ["bond", "fund", "index", "future"])
async def test_unsupported_instrument_types(settings, kind):
    rig = Rig(settings, prices=FakePrices(Security("HOSE", "XYZ", "x", "x", kind)))
    with pytest.raises(UnsupportedInstrument) as e:
        await rig.get("XYZ")
    assert e.value.code == "UNSUPPORTED_INSTRUMENT" and e.value.details["instrument_type"] == kind
    assert rig.calls == {"summary": [], "limits": [], "detail": []}


@pytest.mark.parametrize("kind", ["etf", "covered_warrant"])
async def test_etf_and_covered_warrant_are_supported(settings, kind):
    q = await Rig(settings, prices=FakePrices(Security("HOSE", "FPT", "x", "x", kind))).get()
    assert q.last_price == 44.6


async def test_detail_failure_only_nulls_its_fields_and_is_not_cached(settings):
    rig = Rig(settings, detail_error=SsiUnavailable("lỗi"))
    q = await rig.get()
    assert q.listed_shares is None and q.market_cap_vnd is None and q.icb_industry is None
    assert q.last_price == 44.6 and q.ceiling_price == 47.0
    rig.detail_error = None
    q2 = await rig.get()  # kết quả thiếu dữ liệu phụ không bị giữ trong cache
    assert q2.icb_industry == "Phần mềm" and q2.market_cap_vnd is not None
    assert len(rig.calls["summary"]) == 2


async def test_limits_failure_only_nulls_its_fields(settings):
    rig = Rig(settings, limits_error=SsiUnavailable("lỗi"))
    q = await rig.get()
    assert (q.reference_price, q.ceiling_price, q.floor_price) == (None, None, None)
    assert q.last_price == 44.6 and q.change == 0.6125 and q.icb_industry == "Phần mềm"


async def test_symbol_missing_from_limits_table_gives_null_limits(settings):
    q = await Rig(settings, limits=limits_for(symbol="VNM")).get()
    assert q.ceiling_price is None and q.last_price == 44.6


async def test_summary_failure_propagates(settings):
    rig = Rig(settings, summary_error=SsiUnavailable("SSI lỗi"))
    with pytest.raises(SsiUnavailable):
        await rig.get()
    with pytest.raises(DomainError):
        await rig.get()  # lỗi không bị cache


async def test_change_is_computed_when_ssi_lacks_it(settings):
    rig = Rig(settings, rows=[summary(price_change=None, price_change_pct=None, close=44.0)])
    q = await rig.get()
    assert q.change == pytest.approx(0.0125) and q.change_pct == pytest.approx(0.0284, abs=1e-4)


async def test_change_stays_null_without_reference(settings):
    rig = Rig(settings, rows=[summary(price_change=None, price_change_pct=None)], limits_error=SsiUnavailable("x"))
    q = await rig.get()
    assert q.change is None and q.change_pct is None


async def test_foreign_net_needs_both_sides(settings):
    q = await Rig(settings, rows=[summary(foreign_sell_volume=None, foreign_buy_value_vnd=None)]).get()
    assert q.foreign_net_volume is None and q.foreign_net_value_vnd is None
    assert q.foreign_buy_volume == 300_000 and q.foreign_sell_value_vnd == 9_000_000_000


@pytest.mark.parametrize(
    ("shares", "price", "expected"),
    [
        (1_470_000_000, 44.6, 65_562_000_000_000),
        (1_000_000, 43.9875, 43_987_500_000),  # 43.9875 * 1000 không được sinh số lẻ do float
        (123_456_789, 0.1, 12_345_678_900),
        (1, 10.2, 10_200),
    ],
)
async def test_market_cap_math(settings, shares, price, expected):
    detail = SecurityDetail("FPT", "HOSE", "FPT", "FPT", 100, shares, None, None)
    q = await Rig(settings, rows=[summary(close=price)], detail=detail).get()
    assert q.market_cap_vnd == expected and isinstance(q.market_cap_vnd, int)
    assert q.icb_industry is None


async def test_market_cap_null_without_listed_shares_or_price(settings):
    no_shares = SecurityDetail("FPT", "HOSE", "FPT", "FPT", 100, None, None, None)
    assert (await Rig(settings, detail=no_shares).get()).market_cap_vnd is None
    assert (await Rig(settings, rows=[summary(close=None)]).get()).market_cap_vnd is None
    assert (await Rig(settings, detail=None).get()).listed_shares is None  # SSI không có mã


async def test_ttl_final_is_one_hour(settings):
    rig = Rig(settings, now=at(16))
    await rig.get()
    rig.mono = 3599
    await rig.get()
    assert len(rig.calls["summary"]) == 1
    rig.mono = 3601
    await rig.get()
    assert len(rig.calls["summary"]) == 2


async def test_ttl_live_is_thirty_seconds(settings):
    rig = Rig(settings, now=at(10, 30))
    await rig.get()
    rig.mono = 29
    await rig.get()
    assert len(rig.calls["summary"]) == 1
    rig.mono = 31
    await rig.get()
    assert len(rig.calls["summary"]) == 2
    assert len(rig.calls["detail"]) == 1  # chi tiết mã cache 24 giờ


async def test_custom_ttls_are_constructor_parameters(settings):
    rig = Rig(settings, now=at(10, 30))
    rig.service.ttl_live = 5
    await rig.get()
    rig.mono = 6
    await rig.get()
    assert len(rig.calls["summary"]) == 2


async def test_cached_quote_is_not_reused_across_the_close(settings):
    rig = Rig(settings, now=at(14, 59))
    q1 = await rig.get()
    assert q1.data_state == "in_progress"
    rig.now, rig.mono = at(15, 1), 20  # còn trong 30 giây của cache cũ nhưng đã qua 15:00
    q2 = await rig.get()
    assert q2.data_state == "final" and len(rig.calls["summary"]) == 2


async def test_limits_table_is_shared_between_symbols_on_the_same_day(settings):
    table = {**limits_for(symbol="FPT"), **limits_for(symbol="VNM")}
    rig = Rig(settings, limits=table)
    await rig.get()
    rig.prices.security = Security("HOSE", "VNM", "Vinamilk", "Vinamilk", "stock")
    rig.rows = [summary(symbol="VNM")]
    q = await rig.get("VNM")
    assert q.symbol == "VNM" and q.ceiling_price == 47.0
    assert rig.calls["limits"] == [FRI]


async def test_concurrent_requests_share_one_fetch(settings):
    import asyncio

    rig = Rig(settings)
    a, b = await asyncio.gather(rig.get(), rig.get())
    assert a == b and len(rig.calls["summary"]) == 1


async def test_extra_holiday_makes_today_final(settings):
    settings.market_extra_holidays = [FRI]  # ngày nghỉ đột xuất: không có phiên, không gọi nến phút
    prices = FakePrices(bars=_bars())
    q = await Rig(settings, rows=[summary(THU)], limits=limits_for(THU), now=at(10), prices=prices).get()
    assert prices.get_calls == [] and q.trading_date == THU and q.data_state == "final"


def test_tool_description_documents_units_and_alternatives():
    for needle in ("thousand_vnd", "get_price_history", "trần", "trading_date", "in_progress", "UNSUPPORTED_INSTRUMENT"):
        assert needle in TOOL_DESCRIPTION


def test_output_schema_is_stable_and_nullable():
    schema = QuoteOutput.model_json_schema()
    required = set(schema["required"])
    assert required == {"symbol", "exchange", "data_state", "fetched_at"}
    assert schema["properties"]["price_unit"]["default"] == "thousand_vnd"
