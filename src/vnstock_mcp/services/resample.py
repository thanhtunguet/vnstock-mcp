"""Pure OHLCV resampling helpers."""

from __future__ import annotations

from collections import OrderedDict
from datetime import timedelta

from vnstock_mcp.core.models import PriceBar


def resample_hourly_30m(bars: list[PriceBar]) -> list[PriceBar]:
    groups: OrderedDict[tuple[int, int, int, int], list[PriceBar]] = OrderedDict()
    for bar in bars:
        key = (bar.time.year, bar.time.month, bar.time.day, bar.time.hour)
        groups.setdefault(key, []).append(bar)
    return _merge_groups(groups)


def resample_daily_weekly(bars: list[PriceBar]) -> list[PriceBar]:
    groups: OrderedDict[tuple[int, int], list[PriceBar]] = OrderedDict()
    for bar in bars:
        trading_day = bar.time.date()
        iso = trading_day.isocalendar()
        groups.setdefault((iso.year, iso.week), []).append(bar)
    out = _merge_groups(groups)
    for index, bar in enumerate(out):
        normalized_day = bar.time.date() - timedelta(days=bar.time.isoweekday() - 1)
        normalized = bar.time.replace(
            year=normalized_day.year,
            month=normalized_day.month,
            day=normalized_day.day,
            hour=0,
            minute=0,
            second=0,
            microsecond=0,
        )
        out[index] = PriceBar(
            time=normalized,
            open=bar.open,
            high=bar.high,
            low=bar.low,
            close=bar.close,
            volume=bar.volume,
        )
    return out


def resample_daily_monthly(bars: list[PriceBar]) -> list[PriceBar]:
    groups: OrderedDict[tuple[int, int], list[PriceBar]] = OrderedDict()
    for bar in bars:
        groups.setdefault((bar.time.year, bar.time.month), []).append(bar)
    return [
        PriceBar(
            time=bar.time.replace(day=1, hour=0, minute=0, second=0, microsecond=0),
            open=bar.open,
            high=bar.high,
            low=bar.low,
            close=bar.close,
            volume=bar.volume,
        )
        for bar in _merge_groups(groups)
    ]


def _merge_groups(groups: OrderedDict[tuple, list[PriceBar]]) -> list[PriceBar]:
    out: list[PriceBar] = []
    for members in groups.values():
        if not members:
            continue
        ordered = sorted(members, key=lambda bar: bar.time)
        volume = sum(bar.volume for bar in ordered if bar.volume is not None)
        if any(bar.volume is None for bar in ordered):
            volume = None
        out.append(
            PriceBar(
                time=ordered[0].time,
                open=ordered[0].open,
                high=max(bar.high for bar in ordered),
                low=min(bar.low for bar in ordered),
                close=ordered[-1].close,
                volume=volume,
            )
        )
    return out
