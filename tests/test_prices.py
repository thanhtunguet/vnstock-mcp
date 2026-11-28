import asyncio
from datetime import date, datetime, timedelta

import pytest

from conftest import make_bars
from vnstock_mcp.core.errors import InvalidInput, InvalidRange, RangeTooLarge, SsiUnavailable
from vnstock_mcp.services.prices import INTERVAL_SPECS, PriceService, Security, validate_range
from vnstock_mcp.infra.ssi import VN_TZ, PriceBar, PriceSeries

SEC = Security("HOSE", "FPT", "FPT", "FPT", "stock")


def _service(settings, fetcher, clock=None):
    svc = PriceService(None, settings, fetcher, **({"clock": clock} if clock else {}))
    return svc


def test_range_limits():
    # 1D: 730 ngày tính cả hai đầu
    start = date(2024, 1, 1)
    validate_range(start, start + timedelta(days=729), "1D")
    with pytest.raises(RangeTooLarge):
        validate_range(start, start + timedelta(days=730), "1D")
    validate_range(date(2026, 11, 1), date(2026, 11, 14), "5m")
    with pytest.raises(RangeTooLarge) as e:
        validate_range(date(2026, 11, 1), date(2026, 11, 15), "5m")
    assert e.value.code == "RANGE_TOO_LARGE" and e.value.details["max_days"] == 14
    with pytest.raises(InvalidRange):
        validate_range(date(2026, 11, 5), date(2026, 11, 4), "1D")
    with pytest.raises(InvalidRange):
        validate_range(datetime.now(VN_TZ).date() + timedelta(days=2), datetime.now(VN_TZ).date() + timedelta(days=3), "1D")


@pytest.mark.parametrize("spec", INTERVAL_SPECS, ids=lambda s: s.code)
def test_every_interval_has_its_own_limit(spec):
    start = date(2010, 1, 1)
    validate_range(start, start + timedelta(days=spec.max_days - 1), spec.code)
    with pytest.raises(RangeTooLarge) as e:
        validate_range(start, start + timedelta(days=spec.max_days), spec.code)
    assert e.value.details["max_days"] == spec.max_days and e.value.details["interval"] == spec.code


def test_unknown_interval_is_rejected():
    with pytest.raises(InvalidInput):
        validate_range(date(2026, 11, 1), date(2026, 11, 2), "30m")  # SSI không có 30m


def test_limits_shrink_with_finer_intervals():
    days = [s.max_days for s in INTERVAL_SPECS]
    assert days == sorted(days)  # thứ tự khai báo từ khung nhỏ tới lớn


async def test_weekly_and_monthly_bars_keep_the_period_containing_start(settings):
    def bar(y, m, d):
        return PriceBar(datetime(y, m, d, 7, 0, tzinfo=VN_TZ), 1, 2, 1, 2, 10)

    def fetcher(*a):
        # tuần 11-09 chứa 11-11; tháng 10 không giao với khoảng; tuần 11-30 nằm sau end
        return PriceSeries([bar(2026, 11, 2), bar(2026, 11, 9), bar(2026, 11, 16), bar(2026, 11, 30)], "thousand_vnd", datetime.now(VN_TZ), "unknown")

    svc = _service(settings, fetcher)
    res = await svc._fetch(SEC, date(2026, 11, 11), date(2026, 11, 27), "1W")
    assert [b.time.day for b in res.series.bars] == [9, 16]

    def monthly(*a):
        return PriceSeries([bar(2026, 9, 1), bar(2026, 10, 1), bar(2026, 11, 1)], "thousand_vnd", datetime.now(VN_TZ), "unknown")

    svc = _service(settings, monthly)
    res = await svc._fetch(SEC, date(2026, 10, 15), date(2026, 11, 27), "1M")
    assert [b.time.month for b in res.series.bars] == [10, 11]
    res = await _service(settings, fetcher)._fetch(SEC, date(2026, 11, 11), date(2026, 11, 27), "1D")
    assert [b.time.day for b in res.series.bars] == [16]  # khung ngày vẫn lọc đúng theo ngày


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
