"""Adapter SSI: chuẩn hóa danh mục, OHLCV và lỗi nguồn. Mọi hàm ở đây là đồng bộ (blocking)."""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass
from datetime import date, datetime
from typing import Any, Iterable
from zoneinfo import ZoneInfo

from vnstock_mcp.core.errors import InvalidInput, SsiUnavailable, UnsupportedInstrument
from vnstock_mcp.core.normalize import normalize_symbol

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
    volume: int | None


@dataclass(frozen=True)
class PriceSeries:
    bars: list[PriceBar]
    price_unit: str
    fetched_at: datetime
    adjustment_status: str
    derived_from: str | None = None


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
    return _series_from_frame(frame, interval, asset)


# Cách SSI điều chỉnh giá theo khung nến (đo 2026-11-27 trên cổ tức tiền VNM/FPT, thưởng VPX, quyền mua HAM/VBB;
# xem docs/plans/ssi-data-fields.md): nến ngày/tuần/tháng đã nhân lùi theo `ratio` của sự kiện, nến trong ngày thì chưa.
_ADJUSTMENT_BY_INTERVAL = {"1D": "adjusted", "1W": "adjusted", "1M": "adjusted"}
_ADJUSTED_ASSETS = ("equity", "etf")  # chỉ cổ phiếu và ETF đã kiểm chứng


def _series_from_frame(frame: Any, interval: str, asset: str = "equity") -> PriceSeries:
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
    adjustment = "unknown"
    if asset in _ADJUSTED_ASSETS:
        adjustment = _ADJUSTMENT_BY_INTERVAL.get(interval, "unadjusted")
    unit = {"thousand_vnd": "thousand_vnd", "point": "point"}.get(str(attrs.get("price_unit")), "thousand_vnd")
    return PriceSeries(bars=bars, price_unit=unit, fetched_at=datetime.now(VN_TZ), adjustment_status=adjustment)


# ---------------------------------------------------------------------------------------------
# Dữ liệu phiên, giới hạn giá, sự kiện doanh nghiệp, chỉ số (đợt công cụ đầu tư cho agent).
# Tên trường SSI chỉ xuất hiện ở đây; tầng trên chỉ thấy các dataclass đã chuẩn hóa.
# Cấu trúc phản hồi và đơn vị: docs/plans/ssi-data-fields.md.
# ---------------------------------------------------------------------------------------------

# `summary` và `price_limits` trả giá bằng VND; hệ thống dùng nghìn VND như get_price_history.
# Đã kiểm chứng: close 43987.5 ở `summary` = 43.9875 ở OHLCV (docs/plans/ssi-data-fields.md, câu 1).
VND_PER_PRICE_UNIT = 1000.0

CORPORATE_EVENT_TYPES = (
    "cash_dividend",
    "stock_dividend",
    "bonus_shares",
    "rights_issue",
    "shareholder_meeting",
    "additional_listing",
    "other",
)
# Thứ tự quan trọng: mẫu cụ thể trước mẫu chung. SSI không có trường mã loại nên suy từ tiêu đề.
_EVENT_PATTERNS: tuple[tuple[str, str], ...] = (
    ("stock_dividend", r"trả cổ tức.*bằng cổ phiếu|phát hành cổ phiếu trả cổ tức"),
    ("cash_dividend", r"trả cổ tức"),
    ("bonus_shares", r"cổ phiếu thưởng"),
    ("rights_issue", r"phát hành cổ phiếu cho cổ đông hiện hữu|quyền mua"),
    ("shareholder_meeting", r"đhđcđ|đại hội|lấy ý kiến cổ đông"),
    ("additional_listing", r"niêm yết bổ sung|chính thức niêm yết"),
)
_CASH_PER_SHARE = re.compile(r"(\d[\d.,]*)\s*đồng", re.IGNORECASE)
_TITLE_PREFIX = re.compile(r"^\s*[A-Z0-9._\-]+\s+-\s+")


@dataclass(frozen=True)
class DailySummary:
    symbol: str
    trading_date: date
    open: float | None  # giá: nghìn VND
    high: float | None
    low: float | None
    close: float | None
    average: float | None
    price_change: float | None
    price_change_pct: float | None
    matched_volume: int | None
    matched_value_vnd: int | None
    put_through_volume: int | None
    put_through_value_vnd: int | None
    foreign_buy_volume: int | None
    foreign_sell_volume: int | None
    foreign_buy_value_vnd: int | None
    foreign_sell_value_vnd: int | None
    foreign_room_remaining: int | None


@dataclass(frozen=True)
class PriceLimits:
    symbol: str
    exchange: str
    trading_date: date
    reference: float | None  # nghìn VND
    ceiling: float | None
    floor: float | None


@dataclass(frozen=True)
class SecurityDetail:
    symbol: str
    exchange: str | None
    name_vi: str
    name_en: str
    lot_size: int | None
    listed_shares: int | None
    icb_code: str | None
    icb_name: str | None


@dataclass(frozen=True)
class CorporateAction:
    symbol: str
    exchange: str | None
    event_type: str
    title: str
    ex_date: date | None
    record_date: date | None
    issue_date: date | None  # ngày thanh toán/phát hành/công bố tùy loại sự kiện
    ratio: str | None
    cash_per_share_vnd: int | None


@dataclass(frozen=True)
class IndexInfo:
    code: str
    name: str
    board: str


@dataclass(frozen=True)
class IndexDay:
    code: str
    trading_date: date
    value: float | None  # điểm
    change: float | None
    change_pct: float | None
    total_volume: int | None
    total_value_vnd: int | None
    advances: int | None
    declines: int | None
    unchanged: int | None
    ceiling_count: int | None
    floor_count: int | None


@dataclass(frozen=True)
class IndexFlows:
    code: str
    trading_date: date
    foreign_buy_volume: int | None
    foreign_sell_volume: int | None
    foreign_net_volume: int | None
    foreign_net_value_vnd: int | None
    proprietary_buy_value_vnd: int | None
    proprietary_sell_value_vnd: int | None
    proprietary_net_value_vnd: int | None


def _num(value: Any) -> float | None:
    if value is None or value == "":
        return None
    try:
        return float(str(value).replace(",", ""))
    except ValueError:
        raise ValueError(f"giá trị số không hợp lệ: {value!r}") from None


def _int(value: Any) -> int | None:
    n = _num(value)
    return None if n is None else int(round(n))


def _price(value: Any) -> float | None:
    n = _num(value)
    return None if n is None else round(n / VND_PER_PRICE_UNIT, 6)


def _date(value: Any, *, required: bool = False) -> date | None:
    if value is None or value == "":
        if required:
            raise ValueError("thiếu ngày")
        return None
    try:
        return datetime.strptime(str(value).strip(), "%Y/%m/%d").date()
    except ValueError:
        raise ValueError(f"ngày không hợp lệ: {value!r}") from None


def _symbol(raw: dict[str, Any], key: str = "symbol") -> str:
    value = raw.get(key)
    sym = normalize_symbol(value) if isinstance(value, str) else ""
    if not sym:
        raise ValueError(f"dòng thiếu trường {key}")
    return sym


def rows_from_bodies(bodies: Iterable[Any]) -> list[dict[str, Any]]:
    """Gộp `body` của mọi envelope (mỗi trang một envelope). Body 204 là rỗng; body lạ ném ValueError."""
    rows: list[dict[str, Any]] = []
    for body in bodies:
        if isinstance(body, list):
            data: Any = body
        elif isinstance(body, dict) and body.get("code") == 204:
            continue
        elif isinstance(body, dict) and isinstance(body.get("data"), list):
            data = body["data"]
        else:
            raise ValueError("body phản hồi có cấu trúc lạ")
        if not all(isinstance(r, dict) for r in data):
            raise ValueError("phần tử của body không phải đối tượng")
        rows.extend(data)
    return rows


def _call(operation: str, *args: Any, **kwargs: Any) -> list[dict[str, Any]]:
    """Gọi một thao tác `vnstock_oapi` của SSI, gộp các trang. Mọi lỗi nguồn thành SsiUnavailable."""
    import vnstock_oapi as oapi

    try:
        envelopes = getattr(oapi.source(SOURCE), operation)(*args, **kwargs)
        bodies = []
        for env in envelopes:
            if env.http_status != 200:
                raise RuntimeError(f"phản hồi bất thường (http {env.http_status})")
            bodies.append(env.body)
        return rows_from_bodies(bodies)
    except Exception as exc:  # noqa: BLE001
        raise _wrap(exc) from exc


def _parsed(parser: Any, *args: Any) -> Any:
    try:
        return parser(*args)
    except ValueError as exc:
        raise _wrap(exc) from exc


def parse_daily_summary(rows: Iterable[dict[str, Any]]) -> list[DailySummary]:
    out = []
    for r in rows:
        out.append(
            DailySummary(
                symbol=_symbol(r),
                trading_date=_date(r.get("tradingDate"), required=True),  # type: ignore[arg-type]
                open=_price(r.get("open")),
                high=_price(r.get("high")),
                low=_price(r.get("low")),
                close=_price(r.get("close")),
                average=_price(r.get("average")),
                price_change=_price(r.get("priceChange")),
                price_change_pct=_num(r.get("priceChangePercentage")),
                matched_volume=_int(r.get("totalMatch")),
                matched_value_vnd=_int(r.get("totalMatchValue")),
                put_through_volume=_int(r.get("totalDeal")),
                put_through_value_vnd=_int(r.get("totalDealValue")),
                foreign_buy_volume=_int(r.get("totalForeignBuy")),
                foreign_sell_volume=_int(r.get("totalForeignSell")),
                foreign_buy_value_vnd=_int(r.get("totalForeignBuyValue")),
                foreign_sell_value_vnd=_int(r.get("totalForeignSellValue")),
                foreign_room_remaining=_int(r.get("remainForeignRoom")),
            )
        )
    out.sort(key=lambda s: s.trading_date)  # SSI không đảm bảo thứ tự dòng
    return out


def parse_price_limits(rows: Iterable[dict[str, Any]]) -> dict[str, PriceLimits]:
    out: dict[str, PriceLimits] = {}
    for r in rows:
        board = str(r.get("board") or "").upper()
        if board == "DERIVATIVES":
            continue  # phái sinh tính bằng điểm, ngoài phạm vi quote
        sym = _symbol(r)
        out[sym] = PriceLimits(
            symbol=sym,
            exchange=board,
            trading_date=_date(r.get("tradingDate"), required=True),  # type: ignore[arg-type]
            reference=_price(r.get("refPrice")),
            ceiling=_price(r.get("ceiling")),
            floor=_price(r.get("floor")),
        )
    return out


def parse_security_detail(rows: Iterable[dict[str, Any]]) -> SecurityDetail | None:
    rows = list(rows)
    if not rows:
        return None
    r = rows[0]
    return SecurityDetail(
        symbol=_symbol(r),
        exchange=(str(r["board"]).upper() if r.get("board") else None),
        name_vi=(r.get("symbolNameVi") or "").strip(),
        name_en=(r.get("symbolNameEn") or "").strip(),
        lot_size=_int(r.get("lotSize")),
        listed_shares=_int(r.get("listedShare")) or None,
        icb_code=(str(r["icbCode"]).strip() or None) if r.get("icbCode") else None,
        icb_name=(str(r["icbName"]).strip() or None) if r.get("icbName") else None,
    )


def classify_event(title: str) -> str:
    low = title.casefold()
    for event_type, pattern in _EVENT_PATTERNS:
        if re.search(pattern, low):
            return event_type
    log.debug("Loại sự kiện doanh nghiệp chưa biết: %s", title[:120])
    return "other"


def _cash_per_share(title: str) -> int | None:
    m = _CASH_PER_SHARE.search(title)
    if not m:
        return None
    digits = re.sub(r"[.,]", "", m.group(1))  # dấu chấm/phẩy là ngăn cách hàng nghìn trong tiêu đề SSI
    return int(digits) if digits.isdigit() else None


def parse_corporate_actions(rows: Iterable[dict[str, Any]]) -> list[CorporateAction]:
    out = []
    for r in rows:
        title = r.get("eventTitle")
        if not isinstance(title, str) or not title.strip():
            raise ValueError("sự kiện thiếu eventTitle")
        title = title.strip()
        event_type = classify_event(title)
        out.append(
            CorporateAction(
                symbol=_symbol(r),
                exchange=(str(r["exchange"]).upper() if r.get("exchange") else None),
                event_type=event_type,
                title=title,
                ex_date=_date(r.get("exrightDate")),
                record_date=_date(r.get("recordDate")),
                issue_date=_date(r.get("issueDate")),
                ratio=(str(r["ratio"]).strip() or None) if r.get("ratio") else None,
                cash_per_share_vnd=_cash_per_share(title) if event_type == "cash_dividend" else None,
            )
        )
    return out


def parse_index_list(rows: Iterable[dict[str, Any]]) -> list[IndexInfo]:
    out: dict[str, IndexInfo] = {}
    for r in rows:
        code = normalize_symbol(r.get("index") if isinstance(r.get("index"), str) else None)
        if not code:
            raise ValueError("chỉ số thiếu mã")
        out.setdefault(code, IndexInfo(code, (r.get("indexName") or code).strip(), str(r.get("board") or "").upper()))
    return list(out.values())


def _breadth(row: dict[str, Any]) -> dict[str, int | None]:
    keys = {
        "advances": "totalAdvanceStock",
        "declines": "totalDeclineStock",
        "unchanged": "totalNoChangeStock",
        "ceiling_count": "totalCeilingStock",
        "floor_count": "totalFloorStock",
    }
    values = {k: _int(row.get(v)) for k, v in keys.items()}
    # SSI chỉ cấp độ rộng cho chỉ số toàn sàn; chỉ số khác trả 0 hoặc số lệch. Cả bộ bằng 0 nghĩa là không có
    # dữ liệu, trả None để agent không hiểu thành "không mã nào tăng".
    advances, declines, unchanged = values["advances"], values["declines"], values["unchanged"]
    if not (advances or declines or unchanged):
        return {k: None for k in keys}
    return values


def _pick_day(rows: Iterable[dict[str, Any]], day: date) -> dict[str, Any] | None:
    for r in rows:
        if _date(r.get("tradingDate"), required=True) == day:
            return r
    return None


def parse_index_summary(rows: Iterable[dict[str, Any]], code: str, day: date) -> IndexDay | None:
    r = _pick_day(rows, day)
    if r is None:
        return None
    return IndexDay(
        code=code,
        trading_date=day,
        value=_num(r.get("indexValue")),
        change=_num(r.get("indexChange")),
        change_pct=_num(r.get("indexChangePercentage")),
        total_volume=_int(r.get("totalTrade")),
        total_value_vnd=_int(r.get("totalTradeValue")),
        **_breadth(r),  # type: ignore[arg-type]
    )


def parse_index_flows(rows: Iterable[dict[str, Any]], code: str, day: date) -> IndexFlows | None:
    r = _pick_day(rows, day)
    if r is None:
        return None
    prop_buy, prop_sell = _int(r.get("totalPropBuyValue")), _int(r.get("totalPropSellValue"))
    no_prop = not prop_buy and not prop_sell  # 0 cả hai phía nghĩa là chưa có số liệu tự doanh
    no_foreign = not _int(r.get("totalBuyForeign")) and not _int(r.get("totalSellForeign"))
    net_value = _int(r.get("netPurchasesForeignValue"))
    # totalBuyForeignValue/totalSellForeignValue luôn là 0 ở SSI nên không đưa ra.
    return IndexFlows(
        code=code,
        trading_date=day,
        foreign_buy_volume=None if no_foreign else _int(r.get("totalBuyForeign")),
        foreign_sell_volume=None if no_foreign else _int(r.get("totalSellForeign")),
        foreign_net_volume=None if no_foreign else _int(r.get("netPurchasesForeignVolume")),
        foreign_net_value_vnd=None if no_foreign else net_value,
        proprietary_buy_value_vnd=None if no_prop else prop_buy,
        proprietary_sell_value_vnd=None if no_prop else prop_sell,
        proprietary_net_value_vnd=None if no_prop else (prop_buy or 0) - (prop_sell or 0),
    )


def fetch_daily_summary(symbol: str, start: date, end: date) -> list[DailySummary]:
    rows = _call("summary", symbol, start=start.isoformat(), end=end.isoformat())
    return _parsed(parse_daily_summary, rows)


def fetch_price_limits(day: date) -> dict[str, PriceLimits]:
    rows = _call("price_limits", date=day.isoformat())
    return _parsed(parse_price_limits, rows)


def fetch_security_detail(symbol: str) -> SecurityDetail | None:
    rows = _call("security", symbol)
    return _parsed(parse_security_detail, rows)


def fetch_corporate_actions(symbol: str | None, start: date, end: date) -> list[CorporateAction]:
    args = (symbol,) if symbol else ()
    rows = _call("corporate_actions", *args, start=start.isoformat(), end=end.isoformat(), language="vn")
    return _parsed(parse_corporate_actions, rows)


def fetch_index_summary(index: str, day: date) -> IndexDay | None:
    rows = _call("index_summary", index, start=day.isoformat(), end=day.isoformat())
    return _parsed(parse_index_summary, rows, index, day)


def fetch_index_flows(index: str, day: date) -> IndexFlows | None:
    # index_flows (không phải index_summary) mới có dòng tiền của UPCOMINDEX; xem ssi-data-fields.md.
    rows = _call("index_flows", index, start=day.isoformat(), end=day.isoformat())
    return _parsed(parse_index_flows, rows, index, day)


def fetch_index_list() -> list[IndexInfo]:
    rows = _call("index_list")
    return _parsed(parse_index_list, rows)
