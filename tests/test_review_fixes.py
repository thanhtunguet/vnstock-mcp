"""Regression cho các lỗi tìm thấy khi review đợt đa thị trường."""

from __future__ import annotations

import xml.etree.ElementTree as ET
from datetime import date, datetime
from zoneinfo import ZoneInfo

import pytest

from conftest import make_result
from vnstock_mcp.core.errors import InvalidInput, InvalidRange, UnknownSymbol, UnsupportedMarket
from vnstock_mcp.core import flags
from vnstock_mcp.core.models import PriceBar, PriceSeries
from vnstock_mcp.core.price_models import _metadata
from vnstock_mcp.services.charts import render_svg
from vnstock_mcp.services.prices import PriceResult, PriceService, Security
from vnstock_mcp.sources.fhsc import parse_bar_time

NY = ZoneInfo("America/New_York")
GOLD = Security("OTC", "XAU", "Vàng giao ngay", "Gold spot", "commodity", "global_commodity", "OTC")


def gold_result(volume=None, n=5) -> PriceResult:
    bars = [PriceBar(datetime(2026, 3, 2 + i, tzinfo=NY), 2000, 2010, 1990, 2005, volume) for i in range(n)]
    series = PriceSeries(bars, "usd_per_troy_ounce", datetime(2026, 3, 9, tzinfo=NY), "unknown")
    return PriceResult(GOLD, "1D", date(2026, 3, 2), date(2026, 3, 8), series)


def test_gold_metadata_validates_without_vn_exchange():
    meta = _metadata(gold_result())
    assert meta.market == "global_commodity" and meta.venue == "OTC" and meta.exchange is None
    assert meta.currency == "USD" and meta.source == "fhsc"


def test_vn_metadata_keeps_exchange():
    assert _metadata(make_result(3)).exchange == "HOSE"


@pytest.mark.parametrize("chart_type", ["candlestick", "line"])
def test_chart_renders_when_volume_is_none_and_uses_market_timezone(chart_type):
    svg = render_svg(gold_result(), chart_type)
    ET.fromstring(svg)
    assert "nguồn không cung cấp" in svg
    assert "2026-03-02" in svg  # nến 00:00 New York không bị lệch sang ngày khác theo giờ Việt Nam


def test_chart_with_volume_still_shows_max_volume():
    assert "tối đa" in render_svg(make_result(5), "line")


@pytest.mark.parametrize(
    "raw, expected",
    [
        ("2026-03-02T00:00:00Z", datetime(2026, 3, 2, tzinfo=NY)),
        ("2026-03-02", datetime(2026, 3, 2, tzinfo=NY)),
        (1772409600, datetime(2026, 3, 2, tzinfo=NY)),  # 2026-03-02 00:00 UTC, giây
        (1772409600000, datetime(2026, 3, 2, tzinfo=NY)),  # cùng thời điểm, mili giây
    ],
)
def test_fhsc_daily_stamps_keep_trading_date(raw, expected):
    t = parse_bar_time(raw)
    assert t.astimezone(NY).date() == expected.date() == date(2026, 3, 2)
    assert t.weekday() == 0  # thứ Hai, không lùi về Chủ nhật


def test_fhsc_intraday_stamp_is_absolute_instant():
    assert parse_bar_time("2026-03-02T22:00:00Z").astimezone(NY) == datetime(2026, 3, 2, 17, 0, tzinfo=NY)


class _NoPool:
    pass


def _svc(settings, fetcher=lambda *a: None):
    return PriceService(_NoPool(), settings, fetcher)


async def test_gold_is_blocked_while_market_flag_is_off(settings, monkeypatch):
    monkeypatch.delenv("FLAG_MARKET_GLOBAL_COMMODITY_ENABLED", raising=False)
    with pytest.raises(UnsupportedMarket):
        await _svc(settings).get("XAU", None, date(2026, 3, 2), date(2026, 3, 6), "1D", market="global_commodity")


async def test_flag_enables_gold_and_source_is_validated(settings, monkeypatch):
    monkeypatch.setenv("FLAG_MARKET_GLOBAL_COMMODITY_ENABLED", "true")
    with pytest.raises(InvalidInput) as e:
        await _svc(settings).get("XAU", None, date(2026, 3, 2), date(2026, 3, 6), "1D", market="global_commodity", source="ssi")
    assert e.value.details["valid_sources"] == ["fhsc"]
    with pytest.raises(InvalidInput):
        await _svc(settings).get("FPT", "HOSE", date(2026, 3, 2), date(2026, 3, 6), "1D", source="fhsc")


async def test_unknown_market_rejected(settings):
    with pytest.raises(UnsupportedMarket):
        await _svc(settings).get("FPT", None, date(2026, 3, 2), date(2026, 3, 6), "1D", market="crypto")


async def test_range_is_validated_before_any_lookup(settings):
    # pool giả không có .connection(): nếu resolve chạy trước thì sẽ AttributeError thay vì InvalidRange
    with pytest.raises(InvalidRange):
        await _svc(settings).get("NOPE", None, date(2026, 3, 6), date(2026, 3, 2), "1D")


async def test_get_flag_logs_and_falls_back_on_db_error(caplog, monkeypatch):
    monkeypatch.setenv("FLAG_MARKET_X_ENABLED", "true")
    with caplog.at_level("WARNING"):
        assert await flags.get_flag(_NoPool(), "market.x.enabled", False) is True
    assert "feature flag" in caplog.text


async def test_vn_equity_is_always_enabled():
    assert await flags.market_enabled(_NoPool(), "vn_equity") is True


class _GoldPrices:
    def __init__(self, volume=None, n=30):  # nến cuối: 2026-11-30
        self.volume, self.n, self.calls = volume, n, []

    async def get(self, symbol, exchange, start, end, interval, market="vn_equity", source="auto"):
        self.calls.append((market, source))
        base = datetime(2026, 11, 2, tzinfo=NY)
        bars = [
            PriceBar(base.replace(day=1) + __import__("datetime").timedelta(days=i), 2000 + i, 2005 + i, 1995 + i, 2001 + i, self.volume)
            for i in range(self.n)
        ]
        return PriceResult(GOLD, interval, start, end, PriceSeries(bars, "usd_per_troy_ounce", datetime(2026, 11, 30, tzinfo=NY), "unknown"))


async def test_indicators_for_gold_use_market_tz_and_skip_ssi_events():
    from vnstock_mcp.services.indicator_service import IndicatorService

    class Boom:
        async def get(self, *a, **k):
            raise AssertionError("không được gọi corporate actions của SSI cho vàng")

    prices = _GoldPrices()
    svc = IndicatorService(prices, now=lambda: datetime(2026, 12, 15, 12, 0, tzinfo=NY), corporate_actions=Boom())
    out = await svc.compute("XAU", None, "1D", market="global_commodity", lookback=5)
    assert prices.calls == [("global_commodity", "auto")]
    assert out.metadata.market == "global_commodity" and out.metadata.exchange is None
    assert out.last_bar_state == "final"  # nến cuối nằm trước hôm nay theo giờ New York
    assert out.latest.volume is None
    assert any("volume_sma" in w for w in out.warnings)  # mặc định có volume_sma mà nguồn không có volume


async def test_gold_bar_of_today_is_in_progress():
    from vnstock_mcp.services.indicator_service import IndicatorService

    svc = IndicatorService(_GoldPrices(), now=lambda: datetime(2026, 11, 30, 9, 0, tzinfo=NY))
    out = await svc.compute("XAU", None, "1D", market="global_commodity", lookback=5)
    assert out.last_bar_state == "in_progress"  # nến cuối là hôm nay theo giờ New York
