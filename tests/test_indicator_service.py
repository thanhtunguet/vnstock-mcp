import json
from datetime import date, datetime, timedelta, timezone

import pytest

from conftest import make_bars
from vnstock_mcp.services import indicators as ind
from vnstock_mcp.core.errors import InvalidInput
from vnstock_mcp.services.indicator_service import (
    DEFAULT_INDICATORS,
    MAX_INDICATORS,
    TOOL_DESCRIPTION,
    IndicatorService,
    IndicatorSpec,
)
from vnstock_mcp.services.prices import PriceResult, Security
from vnstock_mcp.infra.ssi import VN_TZ, PriceBar, PriceSeries

AFTER_CLOSE = datetime(2026, 11, 27, 16, 0, tzinfo=VN_TZ)  # thứ Sáu, sau 15:00
IN_SESSION = datetime(2026, 11, 27, 10, 0, tzinfo=VN_TZ)
LAST_DAY = date(2026, 11, 27)
SEC = Security("HOSE", "FPT", "FPT", "FPT Corp", "stock")


def daily_bars(closes: list[float], last_day: date = LAST_DAY, volume: int = 1000) -> list[PriceBar]:
    """Nến 1D tăng dần theo ngày thường, nến cuối rơi vào `last_day` (phải là ngày thường)."""
    days: list[date] = []
    d = last_day
    while len(days) < len(closes):
        if d.weekday() < 5:
            days.append(d)
        d -= timedelta(days=1)
    days.reverse()
    return [
        PriceBar(datetime(d.year, d.month, d.day, 7, 0, tzinfo=VN_TZ), c, c + 1, c - 1, c, volume)
        for d, c in zip(days, closes)
    ]


class FakePrices:
    """Thay PriceService: trả đúng danh sách nến đã cho và ghi lại từng lần gọi."""

    def __init__(self, bars: list[PriceBar]) -> None:
        self.bars = bars
        self.calls: list[tuple] = []
        self.adjustment = "unknown"

    async def get(self, symbol, exchange, start, end, interval, market="vn_equity", source="auto"):
        self.calls.append((symbol, exchange, start, end, interval))
        series = PriceSeries(list(self.bars), "thousand_vnd", datetime(2026, 11, 27, 12, 0, tzinfo=VN_TZ), self.adjustment)
        return PriceResult(SEC, interval, start, end, series)


def service(bars, now=AFTER_CLOSE):
    prices = FakePrices(bars)
    return IndicatorService(prices, now=lambda: now), prices  # type: ignore[arg-type]


def rising(n: int, start: float = 50.0, step: float = 0.3) -> list[float]:
    return [start + step * i + (0.5 if i % 3 == 0 else 0.0) for i in range(n)]


def dump(out) -> dict:
    data = out.model_dump(mode="json")
    json.dumps(data, allow_nan=False)  # không NaN/Infinity ở bất kỳ đâu
    return data


# ---------- mặc định, số nến đủ ----------


async def test_defaults_with_enough_bars():
    svc, prices = service(daily_bars(rising(200)))
    out = await svc.compute("FPT", "HOSE")
    data = dump(out)
    assert [r["key"] for r in data["requested"]] == ["rsi14", "macd", "sma20", "sma50", "bollinger20", "volume_sma20"]
    assert len(data["requested"]) == len(DEFAULT_INDICATORS)
    assert data["warnings"] == []
    assert data["last_bar_state"] == "final"
    assert data["series_end"] == "2026-11-27"
    latest = data["latest"]
    assert latest["close"] == pytest.approx(rising(200)[-1], abs=1e-4)
    assert latest["volume"] == 1000
    assert latest["rsi14"] is not None and 0 <= latest["rsi14"] <= 100
    assert set(latest["macd"]) == {"macd", "signal", "hist"} and latest["macd"]["hist"] is not None
    assert set(latest["bollinger20"]) == {"middle", "upper", "lower", "percent_b", "bandwidth"}
    closes = rising(200)
    assert latest["sma20"] == pytest.approx(sum(closes[-20:]) / 20, abs=1e-4)
    assert latest["sma50"] == pytest.approx(sum(closes[-50:]) / 50, abs=1e-4)
    assert latest["volume_sma20"] == pytest.approx(1000)
    assert data["metadata"]["source"] == "ssi" and data["metadata"]["interval"] == "1D"
    assert data["metadata"]["price_unit"] == "thousand_vnd" and data["metadata"]["symbol"] == "FPT"
    assert len(prices.calls) == 1


async def test_none_and_empty_list_use_defaults_and_duplicates_are_removed():
    svc, _ = service(daily_bars(rising(120)))
    a = await svc.compute("FPT", None, indicators=[])
    assert [r.key for r in a.requested] == ["rsi14", "macd", "sma20", "sma50", "bollinger20", "volume_sma20"]
    b = await svc.compute(
        "FPT", None, indicators=[{"name": "sma", "period": 20}, IndicatorSpec(name="sma", period=20), {"name": "sma"}, {"name": "ema", "period": 12}]
    )
    assert [r.key for r in b.requested] == ["sma20", "ema12"]


async def test_values_match_indicator_library():
    closes = rising(120)
    bars = daily_bars(closes)
    svc, _ = service(bars)
    out = await svc.compute(
        "FPT", None, indicators=[{"name": "ema", "period": 10}, {"name": "atr"}, {"name": "rsi", "period": 7}], lookback=3
    )
    assert out.latest.model_extra["ema10"] == pytest.approx(ind.ema(closes, 10)[-1], abs=1e-4)
    assert out.latest.model_extra["rsi7"] == pytest.approx(ind.rsi(closes, 7)[-1], abs=1e-4)
    atr = ind.atr([c + 1 for c in closes], [c - 1 for c in closes], closes, 14)
    assert out.latest.model_extra["atr14"] == pytest.approx(atr[-1], abs=1e-4)


# ---------- cửa sổ khởi động ----------


async def test_warmup_window_for_1d_and_single_call():
    svc, prices = service(daily_bars(rising(300)))
    await svc.compute("FPT", "HOSE")  # mặc định: macd 26+9=35, sma50 -> longest 50; need = 3*50 + 5 = 155
    assert len(prices.calls) == 1
    symbol, exchange, start, end, interval = prices.calls[0]
    assert (symbol, exchange, end, interval) == ("FPT", "HOSE", LAST_DAY, "1D")
    assert (end - start).days + 1 == 243  # ceil(155 * 1.5 + 10)


async def test_warmup_uses_macd_slow_plus_signal_and_lookback():
    svc, prices = service(daily_bars(rising(300)))
    await svc.compute("FPT", None, indicators=[{"name": "macd"}], lookback=10)  # 3 * 35 + 10 = 115
    _, _, start, end, _ = prices.calls[0]
    assert (end - start).days + 1 == 183  # ceil(115 * 1.5 + 10)


async def test_warmup_is_clamped_to_interval_max_days():
    svc, prices = service(daily_bars(rising(50)))
    await svc.compute("FPT", None, indicators=[{"name": "sma", "period": 200}])  # 605 nến -> 918 ngày > 730
    _, _, start, end, _ = prices.calls[0]
    assert (end - start).days + 1 == 730


async def test_intraday_window_is_estimated_from_bars_per_session_and_clamped():
    svc, prices = service(make_bars(100, "1m"))
    await svc.compute("FPT", None, interval="1m")  # 155 nến 1m ~ 1 phiên -> vài ngày, giới hạn 3 ngày
    _, _, start, end, interval = prices.calls[0]
    assert interval == "1m" and (end - start).days + 1 == 3

    svc, prices = service(make_bars(100, "5m"))
    await svc.compute("FPT", None, interval="5m")  # 155 / 54 -> 3 phiên + 1 -> ceil(4 * 1.5) + 4 = 10 ngày
    _, _, start, end, _ = prices.calls[0]
    assert (end - start).days + 1 == 10


async def test_weekly_and_monthly_windows():
    svc, prices = service(make_bars(60, "1W"))
    await svc.compute("FPT", None, interval="1W", indicators=[{"name": "sma", "period": 20}], lookback=5)  # 65 nến
    _, _, start, end, _ = prices.calls[0]
    assert (end - start).days + 1 == 65 * 7 + 14
    svc, prices = service(make_bars(30, "1M"))
    await svc.compute("FPT", None, interval="1M", indicators=[{"name": "sma", "period": 20}], lookback=5)
    _, _, start, end, _ = prices.calls[0]
    assert (end - start).days + 1 == 65 * 31 + 31


async def test_end_date_is_used_and_defaults_to_today_in_vietnam():
    svc, prices = service(daily_bars(rising(100)))
    await svc.compute("FPT", None, end_date="2026-11-20")
    assert prices.calls[0][3] == date(2026, 11, 20)
    await svc.compute("FPT", None)
    assert prices.calls[1][3] == LAST_DAY
    with pytest.raises(InvalidInput):
        await svc.compute("FPT", None, end_date="2026/11/20")


# ---------- thiếu nến ----------


async def test_short_series_gives_nulls_and_warnings_without_raising():
    svc, _ = service(daily_bars(rising(30)))
    out = await svc.compute("FPT", None)
    data = dump(out)
    assert data["latest"]["sma50"] is None
    assert data["latest"]["macd"] is None  # cần 34 nến, có 30
    assert data["latest"]["sma20"] is not None and data["latest"]["rsi14"] is not None
    assert "sma50: cần 50 nến, có 30." in data["warnings"]
    assert "macd: cần 34 nến, có 30." in data["warnings"]
    assert not any(w.startswith("sma20") for w in data["warnings"])
    assert "sma50" not in data["signals"]["close_vs_sma"] and "sma20" in data["signals"]["close_vs_sma"]
    assert data["signals"]["macd_cross"] is None
    assert all(p["sma50"] is None for p in data["points"])


async def test_not_converged_warning_when_fewer_than_three_periods():
    svc, _ = service(daily_bars(rising(40)))
    out = await svc.compute("FPT", None, indicators=[{"name": "rsi", "period": 14}, {"name": "sma", "period": 20}])
    assert out.latest.model_extra["rsi14"] is not None
    assert any(w.startswith("rsi14:") and "chưa hội tụ" in w for w in out.warnings)
    assert not any(w.startswith("sma20") for w in out.warnings)  # SMA không đệ quy


async def test_no_bars_returns_empty_output():
    svc, _ = service([])
    data = dump(await svc.compute("FPT", None))
    assert data["series_end"] is None and data["last_bar_state"] is None
    assert data["points"] == [] and data["latest"]["close"] is None and data["latest"]["rsi14"] is None
    assert data["signals"]["rsi_zone"] is None and data["signals"]["close_vs_sma"] == {}
    assert len(data["warnings"]) == 1 and "Không có nến" in data["warnings"][0]


# ---------- lookback ----------


async def test_lookback_trims_points_and_last_point_matches_latest():
    svc, _ = service(daily_bars(rising(120)))
    out = await svc.compute("FPT", None, lookback=3)
    assert len(out.points) == 3
    assert [p.date for p in out.points] == ["2026-11-25", "2026-11-26", "2026-11-27"]
    assert all(p.timestamp is None for p in out.points)
    last, latest = out.points[-1].model_dump(), out.latest.model_dump()
    for key in ("close", "volume", "rsi14", "sma20", "macd", "bollinger20"):
        assert last[key] == latest[key]

    out = await svc.compute("FPT", None, lookback=60)
    assert len(out.points) == 60


async def test_lookback_larger_than_data_returns_all_bars():
    svc, _ = service(daily_bars(rising(4)))
    out = await svc.compute("FPT", None, lookback=10)
    assert len(out.points) == 4


@pytest.mark.parametrize("lookback", [0, -1, 61, 5.5, True])
async def test_invalid_lookback(lookback):
    svc, prices = service(daily_bars(rising(50)))
    with pytest.raises(InvalidInput):
        await svc.compute("FPT", None, lookback=lookback)
    assert prices.calls == []


# ---------- đầu vào sai ----------


@pytest.mark.parametrize("period", [1, 0, -5, 201, 1000, 14.5])
async def test_invalid_period(period):
    svc, prices = service(daily_bars(rising(50)))
    for name in ("sma", "ema", "rsi", "atr", "volume_sma", "bollinger"):
        with pytest.raises(InvalidInput) as e:
            await svc.compute("FPT", None, indicators=[{"name": name, "period": period}])
        assert e.value.code == "INVALID_INPUT"
    assert prices.calls == []


@pytest.mark.parametrize("period", [2, 200])
async def test_period_bounds_are_inclusive(period):
    svc, _ = service(daily_bars(rising(10)))
    out = await svc.compute("FPT", None, indicators=[{"name": "sma", "period": period}])
    assert out.requested[0].period == period


async def test_unknown_indicator_and_bad_params():
    svc, prices = service(daily_bars(rising(50)))
    bad = [
        [{"name": "stochastic"}],
        [{"period": 14}],
        [{"name": "macd", "period": 12}],
        [{"name": "macd", "params": {"fast": 26, "slow": 12}}],
        [{"name": "macd", "params": {"fast": 12, "slow": 26, "signal": 1}}],
        [{"name": "macd", "params": {"foo": 1}}],
        [{"name": "bollinger", "params": {"k": 0}}],
        [{"name": "bollinger", "params": {"k": 6}}],
        [{"name": "bollinger", "params": {"std": 2}}],
        [{"name": "sma", "params": {"k": 2}}],
    ]
    for spec in bad:
        with pytest.raises(InvalidInput):
            await svc.compute("FPT", None, indicators=spec)
    with pytest.raises(InvalidInput):
        await svc.compute("FPT", None, interval="30m")
    assert prices.calls == []


async def test_at_most_eight_indicators():
    svc, prices = service(daily_bars(rising(150)))
    eight = [{"name": "sma", "period": p} for p in range(2, 10)]
    assert len(eight) == MAX_INDICATORS
    out = await svc.compute("FPT", None, indicators=eight)
    assert len(out.requested) == 8
    with pytest.raises(InvalidInput) as e:
        await svc.compute("FPT", None, indicators=eight + [{"name": "ema", "period": 10}])
    assert e.value.details["max_items"] == 8
    assert len(prices.calls) == 1  # lần vượt giới hạn bị chặn trước khi gọi giá


async def test_custom_macd_and_bollinger_params_are_reflected_in_keys():
    svc, _ = service(daily_bars(rising(150)))
    out = await svc.compute(
        "FPT", None,
        indicators=[{"name": "macd", "params": {"fast": 5, "slow": 10, "signal": 3}}, {"name": "bollinger", "period": 10, "params": {"k": 1.5}}],
    )
    assert [r.key for r in out.requested] == ["macd_5_10_3", "bollinger10_k1.5"]
    assert out.requested[0].params == {"fast": 5, "slow": 10, "signal": 3}
    assert out.latest.model_extra["macd_5_10_3"] is not None


# ---------- tín hiệu ----------


def bullish_then_bearish_closes() -> list[float]:
    down = [100.0 - i for i in range(40)]  # MACD âm
    up = [down[-1] + 2.0 * (i + 1) for i in range(25)]  # kéo MACD lên trên signal
    down_again = [up[-1] - 3.0 * (i + 1) for i in range(25)]  # rồi quay xuống
    return down + up + down_again


def cross_indices(closes: list[float]) -> list[tuple[int, str]]:
    hist = ind.macd(closes).hist
    out = []
    for i in range(1, len(hist)):
        if hist[i - 1] is None or hist[i] is None:
            continue
        if hist[i - 1] <= 0 < hist[i]:
            out.append((i, "bullish"))
        elif hist[i - 1] >= 0 > hist[i]:
            out.append((i, "bearish"))
    return out


async def test_macd_bullish_cross_detected_within_lookback():
    closes = bullish_then_bearish_closes()[:65]
    crosses = cross_indices(closes)
    assert crosses and crosses[-1][1] == "bullish"
    idx = crosses[-1][0]
    bars = daily_bars(closes)
    svc, _ = service(bars)
    out = await svc.compute("FPT", None, indicators=[{"name": "macd"}], lookback=len(closes) - idx + 1)
    assert out.signals.macd_cross is not None
    assert out.signals.macd_cross.type == "bullish"
    assert out.signals.macd_cross.at == bars[idx].time.date().isoformat()

    # lookback quá ngắn để thấy giao cắt thì không có tín hiệu
    out = await svc.compute("FPT", None, indicators=[{"name": "macd"}], lookback=max(1, len(closes) - idx - 1))
    assert out.signals.macd_cross is None


async def test_macd_bearish_cross_is_the_most_recent_one():
    closes = bullish_then_bearish_closes()
    crosses = cross_indices(closes)
    assert [t for _, t in crosses][-2:] == ["bullish", "bearish"]
    idx = crosses[-1][0]
    bars = daily_bars(closes)
    svc, _ = service(bars)
    out = await svc.compute("FPT", None, indicators=[{"name": "macd"}], lookback=60)
    assert out.signals.macd_cross.type == "bearish"
    assert out.signals.macd_cross.at == bars[idx].time.date().isoformat()


async def test_signals_close_vs_sma_rsi_bollinger_and_volume_ratio():
    closes = [50.0] * 60 + [60.0]  # nến cuối vọt lên
    bars = daily_bars(closes)
    bars[-1] = PriceBar(bars[-1].time, 50.0, 61.0, 50.0, 60.0, 5000)
    svc, _ = service(bars)
    out = await svc.compute("FPT", None, lookback=1)
    s = out.signals
    assert s.close_vs_sma["sma20"].position == "above"
    assert s.close_vs_sma["sma20"].distance_pct == pytest.approx((60 / 50.5 - 1) * 100, abs=1e-3)
    assert s.close_vs_sma["sma50"].position == "above"
    assert s.rsi_zone == "overbought"
    assert s.bollinger_position.position == "above_upper" and s.bollinger_position.percent_b > 1
    assert s.volume_ratio == pytest.approx(5000 / ((19 * 1000 + 5000) / 20), abs=1e-3)

    down = [50.0] * 60 + [40.0]
    svc, _ = service(daily_bars(down))
    s = (await svc.compute("FPT", None, lookback=1)).signals
    assert s.close_vs_sma["sma20"].position == "below"
    assert s.rsi_zone == "oversold"
    assert s.bollinger_position.position == "below_lower"

    flat = [50.0] * 70
    svc, _ = service(daily_bars(flat))
    s = (await svc.compute("FPT", None, lookback=1)).signals
    assert s.close_vs_sma["sma20"].position == "at" and s.close_vs_sma["sma20"].distance_pct == 0
    assert s.rsi_zone == "neutral" and s.bollinger_position.position == "inside"
    assert s.bollinger_position.percent_b == 0.5 and s.volume_ratio == 1.0
    assert s.macd_cross is None


async def test_signals_are_empty_when_indicators_not_requested():
    svc, _ = service(daily_bars(rising(100)))
    out = await svc.compute("FPT", None, indicators=[{"name": "ema", "period": 20}, {"name": "atr"}])
    s = out.signals
    assert s.close_vs_sma == {} and s.rsi_zone is None and s.macd_cross is None
    assert s.bollinger_position is None and s.volume_ratio is None


async def test_no_advice_wording_in_output():
    svc, _ = service(daily_bars(rising(100)))
    text = json.dumps((await svc.compute("FPT", None)).model_dump(mode="json"), ensure_ascii=False).lower()
    for word in ("buy", "sell", "khuyến nghị mua", "nên mua", "nên bán"):
        assert word not in text


# ---------- nến chưa đóng ----------


async def test_in_progress_when_last_daily_bar_is_today_before_close():
    svc, _ = service(daily_bars(rising(100)), now=IN_SESSION)
    out = await svc.compute("FPT", None)
    assert out.last_bar_state == "in_progress"
    assert any("chưa đóng" in w and "chỉ báo" in w for w in out.warnings)


async def test_final_after_close_or_for_older_bar_or_weekend():
    svc, _ = service(daily_bars(rising(100)), now=AFTER_CLOSE)
    out = await svc.compute("FPT", None)
    assert out.last_bar_state == "final" and not any("chưa đóng" in w for w in out.warnings)

    svc, _ = service(daily_bars(rising(100), last_day=date(2026, 11, 26)), now=IN_SESSION)  # nến cuối là hôm qua
    assert (await svc.compute("FPT", None)).last_bar_state == "final"

    saturday = datetime(2026, 11, 28, 10, 0, tzinfo=VN_TZ)
    svc, _ = service(daily_bars(rising(100)), now=saturday)
    assert (await svc.compute("FPT", None)).last_bar_state == "final"


async def test_now_in_utc_is_converted_to_vietnam_time():
    now_utc = datetime(2026, 11, 27, 3, 0, tzinfo=VN_TZ).astimezone(timezone.utc)  # 10:00 VN
    svc, _ = service(daily_bars(rising(100)), now=now_utc)
    assert (await svc.compute("FPT", None)).last_bar_state == "in_progress"


async def test_weekly_bar_is_in_progress_until_the_last_trading_day_of_the_week_closes():
    monday = datetime(2026, 11, 23, 7, 0, tzinfo=VN_TZ)
    bars = [PriceBar(monday - timedelta(days=7 * (29 - i)), 50.0 + i, 51.0 + i, 49.0 + i, 50.0 + i, 1000) for i in range(30)]
    svc, _ = service(bars, now=datetime(2026, 11, 26, 16, 0, tzinfo=VN_TZ))  # thứ Năm, thứ Sáu còn phiên
    assert (await svc.compute("FPT", None, interval="1W")).last_bar_state == "in_progress"
    svc, _ = service(bars, now=AFTER_CLOSE)  # thứ Sáu sau 15:00
    assert (await svc.compute("FPT", None, interval="1W")).last_bar_state == "final"


# ---------- nhãn khung trong ngày ----------


async def test_intraday_points_use_timestamps_not_dates():
    bars = make_bars(80, "5m")  # 2026-11-25, từ 09:15, mỗi 5 phút
    svc, _ = service(bars, now=AFTER_CLOSE)
    out = await svc.compute("FPT", None, interval="5m", lookback=3)
    data = dump(out)
    assert all(p["date"] is None and p["timestamp"] for p in data["points"])
    assert data["points"][-1]["timestamp"] == bars[-1].time.astimezone(VN_TZ).isoformat()
    assert data["points"][-1]["timestamp"].endswith("+07:00")
    assert data["series_end"] == data["points"][-1]["timestamp"]
    assert data["metadata"]["interval"] == "5m"
    assert data["last_bar_state"] == "final"


async def test_intraday_last_bar_today_in_session_is_in_progress():
    bars = make_bars(80, "5m")
    svc, _ = service(bars, now=datetime(2026, 11, 25, 14, 0, tzinfo=VN_TZ))  # nến cuối thuộc 25/11, chưa 15:00
    out = await svc.compute("FPT", None, interval="5m")
    assert out.last_bar_state == "in_progress"
    assert any("chưa đóng" in w for w in out.warnings)


async def test_intraday_macd_cross_is_labelled_with_timestamp():
    closes = bullish_then_bearish_closes()[:65]
    t0 = datetime(2026, 11, 25, 9, 15, tzinfo=VN_TZ)
    bars = [PriceBar(t0 + timedelta(minutes=5 * i), c, c + 1, c - 1, c, 1000) for i, c in enumerate(closes)]
    svc, _ = service(bars)
    out = await svc.compute("FPT", None, interval="5m", indicators=[{"name": "macd"}], lookback=60)
    assert out.signals.macd_cross.type == "bullish"
    assert "T" in out.signals.macd_cross.at and out.signals.macd_cross.at.endswith("+07:00")


# ---------- mở rộng cảnh báo, mô tả tool ----------


async def test_extra_warnings_hook_is_appended():
    class WithCorporateActions(IndicatorService):
        async def _extra_warnings(self, result, specs):
            return ["Có ngày không hưởng quyền 2026-11-10."]

    prices = FakePrices(daily_bars(rising(200)))
    svc = WithCorporateActions(prices, now=lambda: AFTER_CLOSE)  # type: ignore[arg-type]
    out = await svc.compute("FPT", None)
    assert out.warnings == ["Có ngày không hưởng quyền 2026-11-10."]


class FakeActions:
    def __init__(self, items=None, exc=None):
        self.items, self.exc, self.calls = items or [], exc, []

    async def get(self, symbol, exchange, start, end):
        self.calls.append((symbol, exchange, start, end))
        if self.exc:
            raise self.exc
        from types import SimpleNamespace

        return SimpleNamespace(items=self.items)


def _item(ex_date, affects=True):
    from types import SimpleNamespace

    return SimpleNamespace(symbol="FPT", event_type="cash_dividend", title="FPT - Trả cổ tức", ex_date=ex_date, affects_price_history=affects)


async def test_corporate_action_warning_uses_real_service_hook():
    actions = FakeActions([_item("2026-11-10"), _item("2026-11-12", affects=False)])
    svc = IndicatorService(FakePrices(daily_bars(rising(200))), now=lambda: AFTER_CLOSE, corporate_actions=actions)  # type: ignore[arg-type]
    out = await svc.compute("FPT", None)
    assert len([w for w in out.warnings if "2026-11-10" in w]) == 1 and not any("2026-11-12" in w for w in out.warnings)
    _, _, start, end = actions.calls[0]
    assert (end - start).days + 1 <= 30  # chỉ tra 30 ngày gần nhất để không chờ SSI giới hạn tốc độ


async def test_no_corporate_action_lookup_for_adjusted_prices():
    actions = FakeActions([_item("2026-11-10")])
    prices = FakePrices(daily_bars(rising(200)))
    prices.adjustment = "adjusted"
    svc = IndicatorService(prices, now=lambda: AFTER_CLOSE, corporate_actions=actions)  # type: ignore[arg-type]
    out = await svc.compute("FPT", None)
    assert actions.calls == [] and out.warnings == []
    assert out.metadata.adjustment_status == "adjusted"


async def test_corporate_action_lookup_failure_does_not_break_indicators():
    from vnstock_mcp.core.errors import SsiUnavailable

    svc = IndicatorService(FakePrices(daily_bars(rising(200))), now=lambda: AFTER_CLOSE, corporate_actions=FakeActions(exc=SsiUnavailable("x")))  # type: ignore[arg-type]
    out = await svc.compute("FPT", None)
    assert out.latest.close is not None and out.warnings == []


def test_tool_description_documents_units_and_caveats():
    for phrase in ("nghìn VND", "get_corporate_actions", "unadjusted", "không phải khuyến nghị", "in_progress"):
        assert phrase in TOOL_DESCRIPTION


async def test_output_never_contains_nan_even_for_flat_prices():
    svc, _ = service(daily_bars([50.0] * 120))
    data = dump(await svc.compute("FPT", None, indicators=[{"name": "rsi"}, {"name": "bollinger"}, {"name": "atr"}, {"name": "macd"}]))
    assert data["latest"]["rsi14"] == 50.0
    assert data["latest"]["macd"] == {"macd": 0.0, "signal": 0.0, "hist": 0.0}
