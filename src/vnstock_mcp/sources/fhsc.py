"""FHSC adapter for global commodities."""

from __future__ import annotations

import logging
from datetime import date, datetime
from zoneinfo import ZoneInfo

from vnstock_mcp.core.errors import SourceUnavailable, UnsupportedInstrument
from vnstock_mcp.core.models import CatalogRow, PriceBar, PriceSeries

log = logging.getLogger(__name__)
SOURCE = "fhsc"
COMMODITY_SYMBOLS = frozenset({"XAU"})


def fetch_catalog() -> dict[str, list[CatalogRow]]:
    import vnstock_oapi as oapi

    try:
        envelopes = oapi.source(SOURCE).catalog(asset="commodity")
        rows: list[CatalogRow] = []
        for envelope in envelopes:
            if envelope.http_status != 200:
                raise RuntimeError(f"phản hồi bất thường (http {envelope.http_status})")
            body = envelope.body
            if not isinstance(body, dict) or not isinstance(body.get("data"), list):
                raise RuntimeError("phản hồi danh mục hàng hóa bất thường")
            for raw in body["data"]:
                if not isinstance(raw, dict):
                    continue
                symbol = str(raw.get("symbol", "")).strip().upper()
                if symbol not in COMMODITY_SYMBOLS:
                    continue
                name = str(raw.get("name", "Gold")).strip()
                rows.append(CatalogRow("global_commodity", "OTC", symbol, name, name, "commodity"))
        return {"OTC": rows}
    except Exception as exc:
        log.warning("Lỗi nguồn FHSC: %s: %s", type(exc).__name__, str(exc)[:300])
        raise SourceUnavailable("Không lấy được dữ liệu vàng từ FHSC, thử lại sau.", source=SOURCE, details={"cause": type(exc).__name__}) from exc


def fetch_ohlcv(symbol: str, instrument_type: str, start: date, end: date, interval: str) -> PriceSeries:
    if instrument_type != "commodity":
        raise UnsupportedInstrument("FHSC hiện chỉ hỗ trợ commodity.", details={"instrument_type": instrument_type})
    if interval not in {"1D", "1W", "1M"}:
        raise ValueError(interval)
    import vnstock_oapi as oapi

    source_interval = "1D"
    try:
        envelopes = oapi.source(SOURCE).ohlc(
            symbol,
            start=start.isoformat(),
            end=end.isoformat(),
            interval=source_interval,
            asset="commodity",
        )
        bars: list[PriceBar] = []
        tz = ZoneInfo("America/New_York")
        for envelope in envelopes:
            if envelope.http_status != 200:
                raise RuntimeError(f"phản hồi bất thường (http {envelope.http_status})")
            body = envelope.body
            if not isinstance(body, dict):
                raise RuntimeError("phản hồi nến FHSC bất thường")
            data = body.get("data")
            if not isinstance(data, dict):
                continue
            series = data.get("series")
            if not isinstance(series, list):
                continue
            for raw in series:
                if not isinstance(raw, dict):
                    continue
                timestamp = raw.get("time") or raw.get("timestamp")
                if timestamp is None:
                    continue
                if isinstance(timestamp, (int, float)):
                    moment = datetime.fromtimestamp(float(timestamp), tz=tz)
                else:
                    moment = datetime.fromisoformat(str(timestamp).replace("Z", "+00:00")).astimezone(tz)
                bars.append(PriceBar(
                    time=moment,
                    open=float(raw["open"]),
                    high=float(raw["high"]),
                    low=float(raw["low"]),
                    close=float(raw["close"]),
                    volume=None,
                ))
        bars.sort(key=lambda bar: bar.time)
        return PriceSeries(bars, "usd_per_troy_ounce", datetime.now(tz), "unknown", "1D" if interval != "1D" else None)
    except Exception as exc:
        if isinstance(exc, UnsupportedInstrument):
            raise
        log.warning("Lỗi OHLCV FHSC: %s: %s", type(exc).__name__, str(exc)[:300])
        raise SourceUnavailable("Không lấy được dữ liệu vàng từ FHSC, thử lại sau.", source=SOURCE, details={"cause": type(exc).__name__}) from exc
