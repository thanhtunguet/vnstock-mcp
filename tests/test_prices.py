import asyncio
from datetime import date, datetime, timedelta

import pytest

from conftest import make_bars
from vnstock_mcp.errors import InvalidRange, RangeTooLarge, SsiUnavailable
from vnstock_mcp.prices import PriceService, Security, validate_range
from vnstock_mcp.ssi import VN_TZ, PriceBar, PriceSeries

SEC = Security("HOSE", "FPT", "FPT", "FPT", "stock")


def _service(settings, fetcher, clock=None):
    svc = PriceService(None, settings, fetcher, **({"clock": clock} if clock else {}))
    return svc


def test_range_limits(settings):
    validate_range(date(2025, 1, 1), date(2025, 12, 31), "1D", settings)  # 365 ngày
    validate_range(date(2024, 1, 1), date(2024, 12, 31), "1D", settings)  # 366 ngày (năm nhuận)
    validate_range(date(2025, 1, 1), date(2026, 1, 1), "1D", settings)  # đúng 366 ngày tính cả hai đầu
    with pytest.raises(RangeTooLarge):
        validate_range(date(2025, 1, 1), date(2026, 1, 2), "1D", settings)  # 367 ngày
    validate_range(date(2026, 11, 1), date(2026, 11, 7), "5m", settings)
    with pytest.raises(RangeTooLarge) as e:
        validate_range(date(2026, 11, 1), date(2026, 11, 8), "5m", settings)
    assert e.value.code == "RANGE_TOO_LARGE" and e.value.details["max_days"] == 7
    with pytest.raises(InvalidRange):
        validate_range(date(2026, 11, 5), date(2026, 11, 4), "1D", settings)
    with pytest.raises(InvalidRange):
        validate_range(datetime.now(VN_TZ).date() + timedelta(days=2), datetime.now(VN_TZ).date() + timedelta(days=3), "1D", settings)


async def test_singleflight_and_cache(settings):
    calls = []

    def fetcher(itype, symbol, start, end, interval):
        calls.append(symbol)
        import time

        time.sleep(0.05)
        return PriceSeries(make_bars(3), "thousand_vnd", datetime.now(VN_TZ), "unknown")

    now = [0.0]
    svc = _service(settings, fetcher, lambda: now[0])
    key = ("HOSE", "FPT", date(2026, 11, 2), date(2026, 11, 26), "1D")
    results = await asyncio.gather(*[svc._load(key, lambda: svc._fetch(SEC, date(2026, 11, 2), date(2026, 11, 26), "1D")) for _ in range(5)])
    assert len(calls) == 1 and all(r is results[0] for r in results)
    await svc._load(key, lambda: svc._fetch(SEC, date(2026, 11, 2), date(2026, 11, 26), "1D"))
    assert len(calls) == 1  # trúng cache
    now[0] += settings.price_cache_ttl_seconds + 1
    await svc._load(key, lambda: svc._fetch(SEC, date(2026, 11, 2), date(2026, 11, 26), "1D"))
    assert len(calls) == 2  # hết hạn cache


async def test_errors_are_not_cached(settings):
    n = {"c": 0}

    def fetcher(*a):
        n["c"] += 1
        raise SsiUnavailable("down")

    svc = _service(settings, fetcher)
    key = ("HOSE", "FPT", date(2026, 11, 2), date(2026, 11, 26), "1D")
    for _ in range(2):
        with pytest.raises(SsiUnavailable):
            await svc._load(key, lambda: svc._fetch(SEC, date(2026, 11, 2), date(2026, 11, 26), "1D"))
    assert n["c"] == 2


async def test_fetch_drops_bars_outside_inclusive_range(settings):
    def bar(d, h=7):
        return PriceBar(datetime(2026, 11, d, h, 0, tzinfo=VN_TZ), 1, 1, 1, 1, 1)

    def fetcher(*a):
        return PriceSeries([bar(1), bar(2), bar(26, 14), bar(27)], "thousand_vnd", datetime.now(VN_TZ), "unknown")

    result = await _service(settings, fetcher)._fetch(SEC, date(2026, 11, 2), date(2026, 11, 26), "1D")
    assert [b.time.day for b in result.series.bars] == [2, 26]
    assert result.data_as_of.day == 26


async def test_lru_eviction(settings):
    settings.price_cache_max_entries = 2
    svc = _service(settings, lambda *a: PriceSeries(make_bars(1), "thousand_vnd", datetime.now(VN_TZ), "unknown"))
    for d in (1, 2, 3):
        await svc._load(("k", d), lambda: svc._fetch(SEC, date(2026, 11, 2), date(2026, 11, 3), "1D"))
    assert len(svc._cache) == 2 and ("k", 1) not in svc._cache
