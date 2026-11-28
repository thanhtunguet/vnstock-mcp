from __future__ import annotations

import csv
from pathlib import Path

import pytest

from vnstock_mcp.services import indicators as ind

FIXTURE = Path(__file__).parent / "fixtures" / "indicators_reference.csv"
TOL = 1e-6


def _load() -> dict[str, list[float | None]]:
    with FIXTURE.open(encoding="utf-8", newline="") as f:
        lines = (line for line in f if not line.startswith("#"))
        rows = list(csv.DictReader(lines))
    cols: dict[str, list[float | None]] = {}
    for name in rows[0]:
        if name == "date":
            continue
        cols[name] = [float(r[name]) if r[name] != "" else None for r in rows]
    return cols


REF = _load()
N_BARS = len(REF["close"])


def assert_series(actual: list[float | None], expected: list[float | None], label: str) -> None:
    assert len(actual) == len(expected), label
    for i, (a, e) in enumerate(zip(actual, expected)):
        if e is None:
            assert a is None, f"{label}[{i}] expected None, got {a}"
        else:
            assert a is not None, f"{label}[{i}] expected {e}, got None"
            assert a == pytest.approx(e, abs=TOL, rel=0), f"{label}[{i}]"


def test_fixture_shape():
    assert N_BARS >= 100


def test_sma_matches_reference():
    assert_series(ind.sma(REF["close"], 20), REF["sma_20"], "sma20")


def test_ema_matches_reference():
    assert_series(ind.ema(REF["close"], 20), REF["ema_20"], "ema20")


def test_rsi_matches_reference():
    assert_series(ind.rsi(REF["close"], 14), REF["rsi_14"], "rsi14")


def test_macd_matches_reference():
    res = ind.macd(REF["close"], 12, 26, 9)
    assert_series(res.macd, REF["macd"], "macd")
    assert_series(res.signal, REF["macd_signal"], "signal")
    assert_series(res.hist, REF["macd_hist"], "hist")


def test_bollinger_matches_reference():
    res = ind.bollinger(REF["close"], 20, 2.0)
    assert_series(res.middle, REF["bb_middle"], "middle")
    assert_series(res.upper, REF["bb_upper"], "upper")
    assert_series(res.lower, REF["bb_lower"], "lower")
    assert_series(res.percent_b, REF["bb_percent_b"], "percent_b")
    assert_series(res.bandwidth, REF["bb_bandwidth"], "bandwidth")


def test_atr_matches_reference():
    assert_series(ind.atr(REF["high"], REF["low"], REF["close"], 14), REF["atr_14"], "atr14")


def test_volume_sma_matches_reference():
    assert_series(ind.volume_sma(REF["volume"], 20), REF["volume_sma_20"], "volume_sma20")


def test_warmup_boundaries():
    close = REF["close"]
    assert ind.sma(close, 20).index(next(v for v in ind.sma(close, 20) if v is not None)) == 19
    assert next(i for i, v in enumerate(ind.rsi(close, 14)) if v is not None) == 14
    assert next(i for i, v in enumerate(ind.atr(REF["high"], REF["low"], close, 14)) if v is not None) == 13
    res = ind.macd(close)
    assert next(i for i, v in enumerate(res.macd) if v is not None) == 25
    assert next(i for i, v in enumerate(res.signal) if v is not None) == 33


def test_macd_signal_is_ema_over_non_none_macd_values():
    close = REF["close"]
    res = ind.macd(close, 12, 26, 9)
    first = next(i for i, v in enumerate(res.macd) if v is not None)
    valid = [v for v in res.macd if v is not None]
    expected = ind.ema(valid, 9)
    assert res.signal[: first + 8] == [None] * (first + 8)
    for offset, e in enumerate(expected):
        assert res.signal[first + offset] == e
    for m, s, h in zip(res.macd, res.signal, res.hist):
        if s is None:
            assert h is None
        else:
            assert h == pytest.approx(m - s)


@pytest.mark.parametrize("length", [0, 1, 5, 13, 14, 15, 40, 120])
def test_lengths_preserved(length):
    close = [10.0 + (i % 7) * 0.3 for i in range(length)]
    high = [c + 0.5 for c in close]
    low = [c - 0.5 for c in close]
    assert len(ind.sma(close, 5)) == length
    assert len(ind.ema(close, 5)) == length
    assert len(ind.rsi(close, 14)) == length
    assert len(ind.atr(high, low, close, 14)) == length
    assert len(ind.volume_sma(close, 20)) == length
    m = ind.macd(close)
    assert len(m.macd) == len(m.signal) == len(m.hist) == length
    b = ind.bollinger(close, 20)
    assert len(b.middle) == len(b.upper) == len(b.lower) == len(b.percent_b) == len(b.bandwidth) == length


def test_short_series_all_none():
    close = [10.0, 11.0, 12.0, 11.5, 12.5]
    high = [c + 1 for c in close]
    low = [c - 1 for c in close]
    assert ind.sma(close, 6) == [None] * 5
    assert ind.ema(close, 6) == [None] * 5
    assert ind.rsi(close, 5) == [None] * 5  # cần n + 1 = 6 điểm
    assert ind.atr(high, low, close, 6) == [None] * 5
    assert ind.volume_sma(close, 6) == [None] * 5
    m = ind.macd(close)
    assert m.macd == m.signal == m.hist == [None] * 5
    b = ind.bollinger(close, 6)
    assert b.middle == b.upper == b.lower == b.percent_b == b.bandwidth == [None] * 5
    # Vừa đủ thì có giá trị cuối
    assert ind.rsi(close, 4)[-1] is not None
    assert ind.sma(close, 5)[-1] == pytest.approx(sum(close) / 5)


def test_empty_series():
    assert ind.sma([], 3) == []
    assert ind.rsi([], 14) == []
    assert ind.macd([]).macd == []


def test_flat_series_has_no_division_by_zero():
    flat = [25.0] * 60
    assert [v for v in ind.rsi(flat, 14) if v is not None] == [50.0] * (60 - 14)
    b = ind.bollinger(flat, 20)
    for i in range(19, 60):
        assert b.middle[i] == 25.0
        assert b.upper[i] == b.lower[i] == 25.0
        assert b.percent_b[i] == 0.5
        assert b.bandwidth[i] == 0.0
    assert [v for v in ind.atr(flat, flat, flat, 14) if v is not None] == [0.0] * (60 - 13)
    m = ind.macd(flat)
    assert all(v == pytest.approx(0.0, abs=1e-12) for v in m.hist if v is not None)


def test_flat_series_with_inexact_float_has_zero_bandwidth():
    b = ind.bollinger([0.1] * 30, 20)
    assert b.bandwidth[-1] == 0.0
    assert b.percent_b[-1] == 0.5


def test_rsi_extremes():
    rising = [float(i) for i in range(1, 40)]
    assert ind.rsi(rising, 14)[-1] == 100.0  # avg_loss = 0
    falling = list(reversed(rising))
    assert ind.rsi(falling, 14)[-1] == 0.0


def test_bollinger_zero_middle_gives_none_bandwidth():
    b = ind.bollinger([1.0, -1.0] * 5, 2)
    assert b.middle[-1] == 0.0
    assert b.bandwidth[-1] is None


@pytest.mark.parametrize("bad", [0, -1, -14])
def test_non_positive_period_raises(bad):
    series = [1.0, 2.0, 3.0]
    for fn in (ind.sma, ind.ema, ind.rsi, ind.bollinger, ind.volume_sma):
        with pytest.raises(ValueError):
            fn(series, bad)
    with pytest.raises(ValueError):
        ind.atr(series, series, series, bad)
    for kwargs in ({"fast": bad}, {"slow": bad}, {"signal": bad}):
        with pytest.raises(ValueError):
            ind.macd(series, **kwargs)


def test_non_integer_period_raises():
    with pytest.raises(ValueError):
        ind.sma([1.0, 2.0], 2.5)  # type: ignore[arg-type]


def test_atr_length_mismatch_raises():
    with pytest.raises(ValueError):
        ind.atr([1.0, 2.0], [1.0], [1.0, 2.0], 1)


def test_period_one():
    close = [3.0, 5.0, 4.0]
    assert ind.sma(close, 1) == close
    assert ind.ema(close, 1) == close
