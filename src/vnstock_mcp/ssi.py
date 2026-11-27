"""Adapter SSI: chuẩn hóa danh mục, OHLCV và lỗi nguồn. Mọi hàm ở đây là đồng bộ (blocking)."""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import date, datetime
from typing import Any, Iterable
from zoneinfo import ZoneInfo

from .errors import InvalidInput, SsiUnavailable, UnsupportedInstrument
from .normalize import normalize_symbol

log = logging.getLogger(__name__)

VN_TZ = ZoneInfo("Asia/Ho_Chi_Minh")
SOURCE = "ssi"
EXCHANGES = ("HOSE", "HNX", "UPCOM")

# stockType của SSI → instrument_type của hệ thống.
_TYPE_MAP = {
    "stock": "stock",
    "etf product": "etf",
    "investment fund": "fund",
    "cw product": "covered_warrant",
    "bond": "bond",
    "future": "future",
}
# instrument_type → asset của vnstock. Quỹ và trái phiếu chưa có tuyến OHLCV từ `ssi`.
PRICE_ASSET = {
    "stock": "equity",
    "etf": "etf",
    "covered_warrant": "warrant",
    "future": "futures",
    "index": "index",
}
INSTRUMENT_TYPES = ("stock", "etf", "fund", "covered_warrant", "bond", "future", "index", "other")


@dataclass(frozen=True)
class SecurityRow:
    exchange: str
    symbol: str
    name_vi: str
    name_en: str
    instrument_type: str


@dataclass(frozen=True)
class PriceBar:
    time: datetime  # có múi giờ Asia/Ho_Chi_Minh
    open: float
    high: float
    low: float
    close: float
    volume: int


@dataclass(frozen=True)
class PriceSeries:
    bars: list[PriceBar]
    price_unit: str
    fetched_at: datetime
    adjustment_status: str


def classify(stock_type: str | None, name_vi: str, name_en: str) -> str:
    if stock_type:
        return _TYPE_MAP.get(stock_type.strip().lower(), "other")
    # SSI để trống stockType cho cả chỉ số (không có tên) lẫn một số cổ phiếu (có tên).
    return "stock" if (name_vi or name_en) else "index"


def parse_catalog_rows(exchange: str, rows: Iterable[dict[str, Any]]) -> list[SecurityRow]:
    """Chuẩn hóa một danh sách `securitiesByBoard`. Ném ValueError nếu schema lạ."""
    out: dict[str, SecurityRow] = {}
    for raw in rows:
        if not isinstance(raw, dict) or not isinstance(raw.get("symbol"), str):
            raise ValueError("dòng danh mục thiếu trường symbol")
        symbol = normalize_symbol(raw["symbol"])
        if not symbol:
            raise ValueError(f"mã không hợp lệ: {raw['symbol']!r}")
        name_vi = (raw.get("symbolNameVi") or "").strip()
        name_en = (raw.get("symbolNameEn") or "").strip()
        out[symbol] = SecurityRow(
            exchange=exchange,
            symbol=symbol,
            name_vi=name_vi,
            name_en=name_en,
            instrument_type=classify(raw.get("stockType"), name_vi, name_en),
        )
    return list(out.values())


def _wrap(exc: Exception) -> SsiUnavailable:
    # Không đưa nguyên thông điệp nguồn ra ngoài vì có thể chứa chi tiết nội bộ.
    log.warning("Lỗi nguồn SSI: %s: %s", type(exc).__name__, str(exc)[:300])
    return SsiUnavailable("Không lấy được dữ liệu từ SSI, thử lại sau.", details={"cause": type(exc).__name__})


def fetch_board(exchange: str) -> list[SecurityRow]:
    import vnstock_oapi as oapi

    try:
        envelopes = oapi.source(SOURCE).symbols(board=exchange)
        rows: list[dict[str, Any]] = []
        for env in envelopes:
            if env.http_status != 200 or not isinstance(env.body, list):
                raise RuntimeError(f"phản hồi bất thường (http {env.http_status})")
            rows.extend(env.body)
    except Exception as exc:  # noqa: BLE001 - mọi lỗi nguồn đều thành SsiUnavailable
        raise _wrap(exc) from exc
    try:
        return parse_catalog_rows(exchange, rows)
    except ValueError as exc:
        raise _wrap(exc) from exc


def fetch_catalog() -> dict[str, list[SecurityRow]]:
    """Lấy cả ba sàn; lỗi một sàn làm hỏng cả lần đồng bộ để không ghi snapshot thiếu."""
    return {exchange: fetch_board(exchange) for exchange in EXCHANGES}


def fetch_ohlcv(instrument_type: str, symbol: str, start: date, end: date, interval: str) -> PriceSeries:
    asset = PRICE_ASSET.get(instrument_type)
    if asset is None:
        raise UnsupportedInstrument(
            f"Loại chứng khoán '{instrument_type}' chưa có dữ liệu giá từ SSI.",
            details={"instrument_type": instrument_type},
        )
    import vnstock

    try:
        market = vnstock.Market(source=SOURCE)
        frame = getattr(market, asset)(symbol).ohlcv(
            start=start.isoformat(), end=end.isoformat(), interval=interval, floating=None
        )
    except Exception as exc:  # noqa: BLE001
        name = type(exc).__name__
        if name == "InputError":
            raise InvalidInput(str(exc)[:200]) from exc
        raise _wrap(exc) from exc
    return _series_from_frame(frame, interval)


def _series_from_frame(frame: Any, interval: str) -> PriceSeries:
    attrs = dict(getattr(frame, "attrs", {}) or {})
    bars: list[PriceBar] = []
    for row in frame.itertuples(index=False):
        ts = row.time.to_pydatetime() if hasattr(row.time, "to_pydatetime") else row.time
        ts = ts.replace(tzinfo=VN_TZ) if ts.tzinfo is None else ts.astimezone(VN_TZ)
        bars.append(
            PriceBar(
                time=ts,
                open=float(row.open),
                high=float(row.high),
                low=float(row.low),
                close=float(row.close),
                volume=int(row.volume),
            )
        )
    bars.sort(key=lambda b: b.time)
    # Giữ "unknown" cho tới khi xác minh được cách SSI điều chỉnh giá (kế hoạch mục 4).
    adjustment = "unknown"
    unit = {"thousand_vnd": "thousand_vnd", "point": "point"}.get(str(attrs.get("price_unit")), "thousand_vnd")
    return PriceSeries(bars=bars, price_unit=unit, fetched_at=datetime.now(VN_TZ), adjustment_status=adjustment)
