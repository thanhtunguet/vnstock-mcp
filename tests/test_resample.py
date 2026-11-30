from datetime import datetime
from zoneinfo import ZoneInfo

from vnstock_mcp.core.models import PriceBar
from vnstock_mcp.services.resample import resample_daily_monthly, resample_daily_weekly, resample_hourly_30m


TZ = ZoneInfo("America/New_York")


def bar(day: int, month: int, year: int = 2026, hour: int = 10, minute: int = 0, volume: int | None = 10):
    return PriceBar(datetime(year, month, day, hour, minute, tzinfo=TZ), 1, 3, 0.5, 2, volume)


def test_resample_30m_to_hourly():
    bars = [bar(1, 1, minute=0), bar(1, 1, minute=30)]
    out = resample_hourly_30m(bars)
    assert len(out) == 1
    assert out[0].time.minute == 0
    assert out[0].volume == 20


def test_resample_week_across_year():
    bars = [bar(29, 12, year=2025), bar(30, 12, year=2025), bar(5, 1, year=2026)]
    out = resample_daily_weekly(bars)
    assert len(out) == 2
    assert out[-1].time == datetime(2026, 1, 5, tzinfo=TZ)


def test_resample_month_leap_year():
    bars = [bar(28, 2, year=2024), bar(29, 2, year=2024)]
    out = resample_daily_monthly(bars)
    assert len(out) == 1
    assert out[0].time.day == 1


def test_resample_volume_null_if_any_bar_null():
    bars = [bar(1, 1, minute=0, volume=10), bar(1, 1, minute=30, volume=None)]
    assert resample_hourly_30m(bars)[0].volume is None
