from __future__ import annotations

import os
from datetime import date, datetime, timedelta

import pytest

from vnstock_mcp.core.config import Settings
from vnstock_mcp.services.prices import PriceResult, Security
from vnstock_mcp.infra.ssi import VN_TZ, PriceBar, PriceSeries


@pytest.fixture
def settings(tmp_path) -> Settings:
    return Settings(charts_dir=tmp_path / "charts", public_base_url="https://stock.example.com/", _env_file=None)


def make_bars(n: int = 10, interval: str = "1D", start_price: float = 50.0) -> list[PriceBar]:
    bars = []
    for i in range(n):
        if interval == "1D":
            t = datetime(2026, 11, 2, 7, 0, tzinfo=VN_TZ).replace(day=2 + i % 28)
        elif interval in ("1W", "1M"):
            t = datetime(2026, 1, 5, 7, 0, tzinfo=VN_TZ) + timedelta(days=i * (7 if interval == "1W" else 28))
        else:
            t = datetime(2026, 11, 25, 9, 15, tzinfo=VN_TZ) + timedelta(minutes=5 * i)
        p = start_price + (i % 5) - 2
        bars.append(PriceBar(t, p, p + 1.5, p - 1.2, p + (0.8 if i % 3 else -0.8), 1000 * (i + 1)))
    return bars


def make_result(n: int = 10, interval: str = "1D", symbol: str = "FPT", unit: str = "thousand_vnd") -> PriceResult:
    sec = Security("HOSE", symbol, "Công ty <Cổ phần> FPT & Co", "FPT Corp", "stock")
    series = PriceSeries(make_bars(n, interval), unit, datetime(2026, 11, 27, 12, 0, tzinfo=VN_TZ), "unknown")
    return PriceResult(sec, interval, date(2026, 11, 2), date(2026, 11, 26), series)


TEST_DB = os.environ.get("TEST_DATABASE_URL")
requires_db = pytest.mark.skipif(not TEST_DB, reason="cần TEST_DATABASE_URL trỏ tới PostgreSQL 18 có pg_textsearch")
