"""`compute_indicators`: tính chỉ báo kỹ thuật phía server trên OHLCV mà `PriceService` đang lấy (WP6b).

Luồng: kiểm tra đầu vào -> tính số nến khởi động và đổi ra số ngày lịch -> gọi `PriceService.get` **một lần** ->
tính chỉ báo bằng `indicators.py` -> gom `latest`, `points`, `signals`, `warnings`.

Quy ước đầu vào (vi phạm thì `InvalidInput`, mã `INVALID_INPUT`):

- ``indicators``: tối đa 8 phần tử (đếm trên danh sách gửi lên, trước khi loại trùng). ``None`` hoặc danh sách rỗng
  dùng mặc định ``rsi14, macd, sma20, sma50, bollinger20, volume_sma20``. Phần tử trùng (cùng tên và cùng tham số
  sau khi điền mặc định) chỉ giữ lần đầu.
- ``period``: số nguyên **2..200** (1 và nhỏ hơn đều không hợp lệ, vì SMA/RSI/Bollinger chu kỳ 1 vô nghĩa).
  Không có ``period`` thì dùng mặc định của chỉ báo. ``macd`` không nhận ``period``, chỉ nhận
  ``params={fast, slow, signal}`` (số nguyên 2..200, ``fast < slow``, mặc định 12/26/9). ``bollinger`` nhận
  ``params={k}`` (0 < k <= 5, mặc định 2.0). Các chỉ báo khác không nhận ``params``.
- ``lookback``: 1..60 (mặc định 5).

Quy ước đầu ra: không có NaN/Infinity, chỗ thiếu là ``None``; số thực làm tròn 4 chữ số. Giá tính theo đơn vị của
nguồn (nghìn VND), nên mọi chỉ báo theo giá (SMA, EMA, ATR, dải Bollinger, MACD) cũng là nghìn VND.

Điểm mở rộng cho cảnh báo: `IndicatorService._extra_warnings` (mặc định không có cảnh báo nào). WP7 có thể kế thừa
và thêm cảnh báo sự kiện doanh nghiệp (`affects_price_history`) mà không phải sửa `compute`.
"""

from __future__ import annotations

import logging
import math
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from typing import Any, Callable, Iterable, Literal, Sequence

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from . import indicators as ind
from vnstock_mcp.core.errors import DomainError, InvalidInput
from vnstock_mcp.services.market_calendar import add_trading_days, bar_state, last_closed_session
from vnstock_mcp.core.price_models import PriceMetadata, _metadata
from vnstock_mcp.services.prices import INTERVALS, SPEC_BY_CODE, PriceResult, PriceService
from vnstock_mcp.infra.ssi import VN_TZ, PriceBar
from vnstock_mcp.core.markets import get_market
from zoneinfo import ZoneInfo

log = logging.getLogger(__name__)
# Chỉ tra sự kiện của 30 ngày gần nhất: SSI giới hạn tốc độ corporateActions (~1,2 giây mỗi đoạn 5 ngày, gọi tuần tự),
# nên tra 120 ngày làm chậm mỗi lần tính chỉ báo hàng chục giây. Đoạn đã tra được cache 6 giờ.
_CA_WARN_DAYS = 30

__all__ = [
    "TOOL_DESCRIPTION",
    "INDICATORS_FIELD_DESCRIPTION",
    "LOOKBACK_FIELD_DESCRIPTION",
    "END_DATE_FIELD_DESCRIPTION",
    "MAX_INDICATORS",
    "MIN_PERIOD",
    "MAX_PERIOD",
    "MIN_LOOKBACK",
    "MAX_LOOKBACK",
    "DEFAULT_LOOKBACK",
    "DEFAULT_INDICATORS",
    "IndicatorName",
    "IndicatorSpec",
    "RequestedIndicator",
    "MacdValue",
    "BollingerValue",
    "IndicatorPoint",
    "IndicatorLatest",
    "CloseVsSma",
    "MacdCross",
    "BollingerSignal",
    "IndicatorSignals",
    "IndicatorsOutput",
    "IndicatorService",
]

IndicatorName = Literal["sma", "ema", "rsi", "macd", "bollinger", "atr", "volume_sma"]
BarStateLiteral = Literal["final", "in_progress"]

MAX_INDICATORS = 8
MIN_PERIOD = 2
MAX_PERIOD = 200
MIN_LOOKBACK = 1
MAX_LOOKBACK = 60
DEFAULT_LOOKBACK = 5
ROUND_DIGITS = 4

# Số nến mỗi phiên dùng để ước số ngày cần lấy cho khung trong ngày (ước dư một chút, không cần chính xác).
_BARS_PER_SESSION = {"1m": 270, "3m": 90, "5m": 54, "15m": 18, "1H": 5}

IN_PROGRESS_WARNING = "Nến cuối chưa đóng nên các chỉ báo và tín hiệu có thể còn thay đổi cho tới khi phiên kết thúc."

_DEFAULT_PERIODS: dict[str, int | None] = {
    "sma": 20, "ema": 20, "rsi": 14, "atr": 14, "volume_sma": 20, "bollinger": 20, "macd": None,
}
_MACD_DEFAULTS = {"fast": 12, "slow": 26, "signal": 9}
_BOLLINGER_K_DEFAULT = 2.0
_BOLLINGER_K_MAX = 5.0

DEFAULT_INDICATORS: tuple[dict[str, Any], ...] = (
    {"name": "rsi", "period": 14},
    {"name": "macd"},
    {"name": "sma", "period": 20},
    {"name": "sma", "period": 50},
    {"name": "bollinger", "period": 20},
    {"name": "volume_sma", "period": 20},
)

INDICATORS_FIELD_DESCRIPTION = (
    f"Danh sách chỉ báo cần tính, tối đa {MAX_INDICATORS} phần tử. Mỗi phần tử là {{name, period?, params?}} với name là một trong "
    "sma, ema, rsi, macd, bollinger, atr, volume_sma. "
    f"period là số nguyên từ {MIN_PERIOD} đến {MAX_PERIOD} (ngoài khoảng này trả INVALID_INPUT); bỏ trống thì dùng mặc định "
    "(sma/ema/volume_sma/bollinger 20, rsi/atr 14). macd không nhận period mà nhận params {fast, slow, signal} (mặc định 12, 26, 9); "
    "bollinger nhận thêm params {k} (độ lệch chuẩn, mặc định 2). "
    "Bỏ trống cả danh sách thì tính mặc định: rsi 14, macd 12/26/9, sma 20, sma 50, bollinger 20, volume_sma 20. "
    "Phần tử trùng nhau chỉ tính một lần."
)
LOOKBACK_FIELD_DESCRIPTION = (
    f"Số điểm (nến) gần nhất trả về trong points, từ {MIN_LOOKBACK} đến {MAX_LOOKBACK}, mặc định {DEFAULT_LOOKBACK}. "
    "Cũng là cửa sổ để tìm giao cắt MACD."
)
END_DATE_FIELD_DESCRIPTION = (
    "Ngày cuối của dữ liệu, dạng YYYY-MM-DD theo giờ Việt Nam; mặc định là hôm nay. Dùng để tính chỉ báo tại một ngày trong quá khứ."
)

TOOL_DESCRIPTION = (
    "Tính chỉ báo kỹ thuật (SMA, EMA, RSI, MACD, Bollinger, ATR, trung bình khối lượng) phía server trên nến OHLCV của SSI và "
    "trả giá trị mới nhất (latest), vài điểm gần nhất (points) cùng các tín hiệu mô tả trạng thái (signals). "
    "Dùng khi cần biết 'RSI/MA/MACD hiện tại là bao nhiêu' mà không muốn tự tính từ get_price_history. "
    "Server tự lấy thêm nến khởi động (khoảng 3 lần chu kỳ dài nhất) để chỉ báo hội tụ; thiếu nến thì chỉ báo bị ảnh hưởng là null "
    "và warnings ghi 'cần N nến, có M'. "
    "Đơn vị: giá và mọi chỉ báo theo giá (SMA, EMA, ATR, dải Bollinger, MACD) tính theo nghìn VND (price_unit trong metadata); "
    "RSI từ 0 đến 100; percent_b và bandwidth là tỷ lệ (không phải %); distance_pct là phần trăm; khối lượng là số cổ phiếu. "
    "Quy ước công thức: SMA là trung bình cộng n nến gần nhất; EMA có hệ số 2/(n+1), khởi tạo bằng SMA n nến đầu; "
    "RSI và ATR làm mượt kiểu Wilder (mặc định n=14); MACD = EMA nhanh - EMA chậm (12/26), signal là EMA 9 của MACD, "
    "hist = MACD - signal; Bollinger dùng SMA n, độ lệch chuẩn tổng thể, dải ±k lần (mặc định n=20, k=2), "
    "percent_b = (đóng cửa - dải dưới) / (dải trên - dải dưới). Giá trị có thể lệch nhẹ so với biểu đồ dùng chu kỳ hoặc cách khởi tạo khác. "
    f"indicators tối đa {MAX_INDICATORS} phần tử, period từ {MIN_PERIOD} đến {MAX_PERIOD}; lookback từ {MIN_LOOKBACK} đến {MAX_LOOKBACK}. "
    "interval cùng enum với get_price_history (1m, 3m, 5m, 15m, 1H, 1D, 1W, 1M), mặc định 1D; khung nhỏ chỉ có vài ngày dữ liệu nên "
    "chỉ báo chu kỳ dài có thể thiếu nến. "
    "Lưu ý về điều chỉnh giá (xem metadata.adjustment_status): nến 1D/1W/1M của cổ phiếu và ETF đã điều chỉnh lùi theo quyền (cổ tức, thưởng, "
    "quyền mua) nên chỉ báo liên tục qua ngày không hưởng quyền; nến trong ngày (1m đến 1H) CHƯA điều chỉnh (unadjusted), nên chỉ báo "
    "trên khung đó có thể lệch quanh ngày không hưởng quyền: khi đó warnings nêu ngày không hưởng quyền, và get_corporate_actions cho biết chi tiết. "
    "last_bar_state='in_progress' nghĩa là nến cuối chưa đóng (đang trong phiên) nên chỉ báo còn thay đổi; gọi get_market_session để biết phiên hiện tại. "
    "signals chỉ mô tả trạng thái hiện tại (giá trên/dưới SMA, RSI quá mua/quá bán, giao cắt MACD, vị trí so với dải Bollinger, "
    "khối lượng so với trung bình), không phải khuyến nghị mua hoặc bán; cần kết hợp thêm bối cảnh thị trường, tin tức và quản trị rủi ro."
)


# --------------------------------------------------------------------------------------------------------------
# Mô hình đầu vào và đầu ra
# --------------------------------------------------------------------------------------------------------------


class IndicatorSpec(BaseModel):
    """Một chỉ báo cần tính. Khoảng giá trị của `period`/`params` được kiểm tra trong service (trả INVALID_INPUT)."""

    name: IndicatorName = Field(description="Tên chỉ báo: sma, ema, rsi, macd, bollinger, atr hoặc volume_sma.")
    period: int | None = Field(
        None,
        description=f"Chu kỳ, số nguyên {MIN_PERIOD}..{MAX_PERIOD}. Bỏ trống thì dùng mặc định; không dùng cho macd.",
    )
    params: dict[str, float] | None = Field(
        None,
        description="macd: {fast, slow, signal} (mặc định 12, 26, 9). bollinger: {k} (mặc định 2). Các chỉ báo khác không có params.",
    )


class RequestedIndicator(BaseModel):
    key: str = Field(description="Khóa của chỉ báo trong latest, points và signals, ví dụ 'rsi14', 'sma20', 'macd', 'bollinger20'.")
    name: IndicatorName
    period: int | None = Field(description="Chu kỳ đã điền mặc định; null với macd.")
    params: dict[str, float] = Field(description="Tham số đã điền mặc định (macd: fast/slow/signal; bollinger: k); rỗng với chỉ báo khác.")


class MacdValue(BaseModel):
    macd: float | None
    signal: float | None
    hist: float | None


class BollingerValue(BaseModel):
    middle: float | None
    upper: float | None
    lower: float | None
    percent_b: float | None
    bandwidth: float | None


class IndicatorPoint(BaseModel):
    """Một điểm: nhãn thời gian, close, volume và mỗi chỉ báo đã chọn là một khóa (xem `requested[].key`)."""

    model_config = ConfigDict(extra="allow")

    date: str | None = Field(None, description="Chỉ có ở khung 1D/1W/1M, cùng quy ước với get_price_history.")
    timestamp: str | None = Field(None, description="Chỉ có ở khung trong ngày, ISO 8601 giờ Việt Nam.")
    close: float
    volume: int | None


class IndicatorLatest(BaseModel):
    """Giá trị tại nến cuối: close, volume và mỗi chỉ báo đã chọn là một khóa (xem `requested[].key`)."""

    model_config = ConfigDict(extra="allow")

    close: float | None
    volume: int | None


class CloseVsSma(BaseModel):
    position: Literal["above", "below", "at"]
    distance_pct: float | None = Field(description="(close / SMA - 1) × 100.")


class MacdCross(BaseModel):
    type: Literal["bullish", "bearish"] = Field(description="bullish: MACD cắt lên signal (hist đổi từ <= 0 sang > 0); bearish: ngược lại.")
    at: str = Field(description="Nhãn (date hoặc timestamp) của nến xảy ra giao cắt gần nhất trong lookback.")


class BollingerSignal(BaseModel):
    position: Literal["above_upper", "below_lower", "inside"]
    percent_b: float | None


class IndicatorSignals(BaseModel):
    """Trạng thái mô tả, không phải khuyến nghị. Trường nào thiếu chỉ báo nguồn hoặc thiếu dữ liệu thì null/rỗng."""

    close_vs_sma: dict[str, CloseVsSma] = Field(
        default_factory=dict, description="Theo từng SMA đã chọn, khóa là requested[].key (ví dụ 'sma20')."
    )
    rsi_zone: Literal["overbought", "oversold", "neutral"] | None = Field(
        None, description="RSI đầu tiên trong danh sách: overbought (>= 70), oversold (<= 30), neutral."
    )
    macd_cross: MacdCross | None = Field(None, description="Giao cắt MACD/signal gần nhất trong lookback nến cuối; null nếu không có.")
    bollinger_position: BollingerSignal | None = Field(None, description="Bollinger đầu tiên trong danh sách.")
    volume_ratio: float | None = Field(None, description="volume / volume_sma (volume_sma đầu tiên trong danh sách).")


class IndicatorsOutput(BaseModel):
    series_end: str | None = Field(description="Nhãn (date hoặc timestamp) của nến cuối cùng; null nếu không có dữ liệu.")
    last_bar_state: BarStateLiteral | None = Field(
        description="final: nến cuối đã đóng; in_progress: nến cuối chưa đóng nên chỉ báo còn thay đổi; null nếu không có nến."
    )
    requested: list[RequestedIndicator]
    latest: IndicatorLatest
    points: list[IndicatorPoint] = Field(description="lookback nến gần nhất, tăng dần theo thời gian.")
    signals: IndicatorSignals
    warnings: list[str]
    metadata: PriceMetadata


# --------------------------------------------------------------------------------------------------------------
# Chuẩn hóa đầu vào
# --------------------------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class _Resolved:
    """Chỉ báo đã điền mặc định và kiểm tra."""

    key: str
    name: str
    period: int | None  # None với macd
    params: tuple[tuple[str, float], ...]
    required_bars: int  # số nến tối thiểu để có giá trị đầu tiên
    span: int  # độ dài dùng tính số nến khởi động (macd: slow + signal)
    recursive: bool  # True nếu giá trị phụ thuộc cả lịch sử (EMA, RSI, ATR, MACD)

    def param(self, name: str) -> float:
        return dict(self.params)[name]


def _check_int(value: Any, field_name: str, label: str) -> int:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or isinstance(value, float) and not value.is_integer():
        raise InvalidInput(f"{label}: {field_name} phải là số nguyên, nhận {value!r}.")
    n = int(value)
    if not MIN_PERIOD <= n <= MAX_PERIOD:
        raise InvalidInput(
            f"{label}: {field_name}={n} ngoài khoảng cho phép {MIN_PERIOD}..{MAX_PERIOD}.",
            details={"min": MIN_PERIOD, "max": MAX_PERIOD, "indicator": label},
        )
    return n


def _fmt_num(x: float) -> str:
    return f"{x:g}"


def _resolve(spec: IndicatorSpec) -> _Resolved:
    name = spec.name
    params = spec.params or {}
    if name == "macd":
        if spec.period is not None:
            raise InvalidInput("macd không nhận period; dùng params {fast, slow, signal}.")
        unknown = sorted(set(params) - set(_MACD_DEFAULTS))
        if unknown:
            raise InvalidInput(f"macd: params không hợp lệ {unknown}; chỉ nhận fast, slow, signal.")
        fast = _check_int(params.get("fast", _MACD_DEFAULTS["fast"]), "fast", "macd")
        slow = _check_int(params.get("slow", _MACD_DEFAULTS["slow"]), "slow", "macd")
        sig = _check_int(params.get("signal", _MACD_DEFAULTS["signal"]), "signal", "macd")
        if fast >= slow:
            raise InvalidInput(f"macd: fast ({fast}) phải nhỏ hơn slow ({slow}).")
        key = "macd" if (fast, slow, sig) == (12, 26, 9) else f"macd_{fast}_{slow}_{sig}"
        return _Resolved(
            key, name, None, (("fast", fast), ("slow", slow), ("signal", sig)),
            required_bars=slow + sig - 1, span=slow + sig, recursive=True,
        )

    period = _check_int(spec.period if spec.period is not None else _DEFAULT_PERIODS[name], "period", name)
    if name == "bollinger":
        unknown = sorted(set(params) - {"k"})
        if unknown:
            raise InvalidInput(f"bollinger: params không hợp lệ {unknown}; chỉ nhận k.")
        k = float(params.get("k", _BOLLINGER_K_DEFAULT))
        if not math.isfinite(k) or not 0 < k <= _BOLLINGER_K_MAX:
            raise InvalidInput(f"bollinger: k={k!r} phải lớn hơn 0 và không quá {_BOLLINGER_K_MAX:g}.")
        key = f"bollinger{period}" + ("" if k == _BOLLINGER_K_DEFAULT else f"_k{_fmt_num(k)}")
        return _Resolved(key, name, period, (("k", k),), required_bars=period, span=period, recursive=False)

    if params:
        raise InvalidInput(f"{name} không nhận params; chỉ nhận period.")
    key = f"{name}{period}"
    required = period + 1 if name == "rsi" else period
    return _Resolved(key, name, period, (), required_bars=required, span=period, recursive=name in ("ema", "rsi", "atr"))


def _coerce_specs(raw: Sequence[IndicatorSpec | dict[str, Any]] | None) -> list[_Resolved]:
    items: Sequence[IndicatorSpec | dict[str, Any]] = raw if raw else DEFAULT_INDICATORS  # type: ignore[assignment]
    if len(items) > MAX_INDICATORS:
        raise InvalidInput(
            f"indicators tối đa {MAX_INDICATORS} phần tử, nhận {len(items)}.", details={"max_items": MAX_INDICATORS}
        )
    resolved: list[_Resolved] = []
    seen: set[str] = set()
    for item in items:
        try:
            spec = item if isinstance(item, IndicatorSpec) else IndicatorSpec.model_validate(item)
        except ValidationError as exc:
            first = exc.errors()[0]
            where = ".".join(str(p) for p in first["loc"])
            raise InvalidInput(
                f"indicators không hợp lệ ({where}): {first['msg']}. name phải là một trong "
                "sma, ema, rsi, macd, bollinger, atr, volume_sma.",
            ) from None
        r = _resolve(spec)
        if r.key not in seen:
            seen.add(r.key)
            resolved.append(r)
    return resolved


def _parse_end_date(value: str | date | None, today: date) -> date:
    if value is None:
        return today
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    try:
        return date.fromisoformat(value)
    except (TypeError, ValueError):
        raise InvalidInput(f"end_date phải có dạng YYYY-MM-DD hợp lệ, nhận được '{str(value)[:20]}'.") from None


def _check_lookback(lookback: Any) -> int:
    if isinstance(lookback, bool) or not isinstance(lookback, int) or not MIN_LOOKBACK <= lookback <= MAX_LOOKBACK:
        raise InvalidInput(
            f"lookback phải là số nguyên từ {MIN_LOOKBACK} đến {MAX_LOOKBACK}, nhận {lookback!r}.",
            details={"min": MIN_LOOKBACK, "max": MAX_LOOKBACK},
        )
    return lookback


def lookback_calendar_days(interval: str, need_bars: int) -> int:
    """Đổi số nến cần lấy sang số ngày lịch (chưa giới hạn bởi `max_days` của khung)."""
    if interval == "1D":
        return math.ceil(need_bars * 1.5 + 10)
    if interval == "1W":
        return need_bars * 7 + 14
    if interval == "1M":
        return need_bars * 31 + 31
    sessions = math.ceil(need_bars / _BARS_PER_SESSION[interval]) + 1  # +1: phiên đầu thường thiếu nến
    return math.ceil(sessions * 1.5) + 4  # 7/5 ngày lịch mỗi phiên cộng đệm cho ngày lễ


# --------------------------------------------------------------------------------------------------------------
# Tính toán
# --------------------------------------------------------------------------------------------------------------


def _r(x: float | None) -> float | None:
    """Làm tròn; None cho None/NaN/Infinity (đầu ra không bao giờ chứa NaN)."""
    if x is None or not math.isfinite(x):
        return None
    return round(float(x), ROUND_DIGITS)


def _macd_value(res: ind.MacdResult, i: int) -> MacdValue | None:
    v = MacdValue(macd=_r(res.macd[i]), signal=_r(res.signal[i]), hist=_r(res.hist[i]))
    # Chưa có signal (còn khởi động) thì coi cả MACD là null để khớp với cảnh báo "cần N nến".
    return None if v.signal is None or v.hist is None else v


def _bollinger_value(res: ind.BollingerResult, i: int) -> BollingerValue | None:
    v = BollingerValue(
        middle=_r(res.middle[i]), upper=_r(res.upper[i]), lower=_r(res.lower[i]),
        percent_b=_r(res.percent_b[i]), bandwidth=_r(res.bandwidth[i]),
    )
    return None if all(x is None for x in v.model_dump().values()) else v


@dataclass
class _Computed:
    spec: _Resolved
    series: Any  # list[float | None] | MacdResult | BollingerResult

    def value_at(self, i: int) -> float | MacdValue | BollingerValue | None:
        if isinstance(self.series, ind.MacdResult):
            return _macd_value(self.series, i)
        if isinstance(self.series, ind.BollingerResult):
            return _bollinger_value(self.series, i)
        return _r(self.series[i])


def _compute_one(spec: _Resolved, bars: Sequence[PriceBar]) -> _Computed:
    closes = [b.close for b in bars]
    if spec.name == "sma":
        return _Computed(spec, ind.sma(closes, spec.period))  # type: ignore[arg-type]
    if spec.name == "ema":
        return _Computed(spec, ind.ema(closes, spec.period))  # type: ignore[arg-type]
    if spec.name == "rsi":
        return _Computed(spec, ind.rsi(closes, spec.period))  # type: ignore[arg-type]
    if spec.name == "atr":
        return _Computed(spec, ind.atr([b.high for b in bars], [b.low for b in bars], closes, spec.period))  # type: ignore[arg-type]
    if spec.name == "volume_sma":
        if any(b.volume is None for b in bars):  # nguồn không có khối lượng (vàng): không có SMA khối lượng
            return _Computed(spec, [None] * len(bars))
        return _Computed(spec, ind.volume_sma([float(b.volume) for b in bars], spec.period))  # type: ignore[arg-type]
    if spec.name == "bollinger":
        return _Computed(spec, ind.bollinger(closes, spec.period, spec.param("k")))  # type: ignore[arg-type]
    if spec.name == "macd":
        return _Computed(spec, ind.macd(closes, int(spec.param("fast")), int(spec.param("slow")), int(spec.param("signal"))))
    raise InvalidInput(f"Chỉ báo không hỗ trợ: {spec.name}")  # pragma: no cover - IndicatorName đã chặn


def _first(computed: Iterable[_Computed], name: str) -> _Computed | None:
    return next((c for c in computed if c.spec.name == name), None)


def _vol(bar: PriceBar) -> int | None:
    return None if bar.volume is None else int(bar.volume)


def _market_tz(market: str) -> ZoneInfo:
    return ZoneInfo(get_market(market).timezone)


def _label(bar: PriceBar, by_date: bool, tz: ZoneInfo = VN_TZ) -> str:
    t = bar.time.astimezone(tz)
    return t.date().isoformat() if by_date else t.isoformat()


def _period_end(bar_date: date, interval: str) -> date:
    if interval == "1W":
        return bar_date + timedelta(days=6)
    first_next = (bar_date.replace(day=1) + timedelta(days=32)).replace(day=1)
    return first_next - timedelta(days=1)


def _compute_bar_state(
    last: PriceBar, interval: str, now: datetime, extra_holidays: Sequence[date], market: str = "vn_equity"
) -> BarStateLiteral:
    """Khung 1D và trong ngày: `bar_state` của ngày của nến. Khung 1W/1M: nến chỉ `final` khi ngày giao dịch cuối của kỳ đã đóng cửa."""
    if market != "vn_equity":
        # Thị trường 24/5 (vàng giao ngay): chưa có lịch phiên riêng. Kỳ của nến chưa kết thúc theo ngày lịch của market
        # thì coi là `in_progress`; kỳ đã qua là `final`. Với khung trong ngày, nến của hôm nay là `in_progress`.
        tz = _market_tz(market)
        today = now.astimezone(tz).date()
        bar_date = last.time.astimezone(tz).date()
        period_end = _period_end(bar_date, interval) if interval in ("1W", "1M") else bar_date
        return "final" if period_end < today else "in_progress"
    bar_date = last.time.astimezone(VN_TZ).date()
    if interval in ("1W", "1M"):
        end = _period_end(bar_date, interval)
        # Ngày giao dịch cuối cùng không muộn hơn cuối kỳ.
        last_td = add_trading_days(end + timedelta(days=1), -1, extra_holidays)
        return "final" if last_closed_session(now, extra_holidays) >= last_td else "in_progress"
    return bar_state(bar_date, now, extra_holidays)


# --------------------------------------------------------------------------------------------------------------
# Service
# --------------------------------------------------------------------------------------------------------------


class IndicatorService:
    """Tính chỉ báo trên nến của `PriceService`. `now` và `extra_holidays` được tiêm vào để test không cần giờ thật."""

    def __init__(
        self,
        prices: PriceService,
        *,
        now: Callable[[], datetime] = lambda: datetime.now(VN_TZ),
        extra_holidays: Iterable[date] = (),
        corporate_actions: Any | None = None,
    ) -> None:
        self.prices = prices
        # CorporateActionService (hoặc đối tượng có `async get(symbol, exchange, start, end)`); None thì bỏ qua cảnh báo sự kiện.
        self._corporate_actions = corporate_actions
        self._now = now
        self._extra_holidays = tuple(extra_holidays)

    async def compute(
        self,
        symbol: str,
        exchange: str | None,
        interval: str = "1D",
        indicators: Sequence[IndicatorSpec | dict[str, Any]] | None = None,
        end_date: str | date | None = None,
        lookback: int = DEFAULT_LOOKBACK,
        market: str = "vn_equity",
        source: str = "auto",
    ) -> IndicatorsOutput:
        """Tính chỉ báo. Lỗi đầu vào raise `InvalidInput`; lỗi của `PriceService` (mã lạ, khoảng ngày...) đi thẳng lên.

        Thiếu nến không raise: chỉ báo bị ảnh hưởng là `None` và `warnings` giải thích.
        """
        if interval not in INTERVALS:
            raise InvalidInput(f"interval phải là một trong {', '.join(INTERVALS)}.")
        lookback = _check_lookback(lookback)
        specs = _coerce_specs(indicators)
        now = self._now()
        end = _parse_end_date(end_date, now.astimezone(_market_tz(market)).date())

        need = 3 * max(s.span for s in specs) + lookback
        days = min(lookback_calendar_days(interval, need), SPEC_BY_CODE[interval].max_days)
        start = end - timedelta(days=days - 1)
        result = await self.prices.get(symbol, exchange, start, end, interval, market=market, source=source)  # gọi đúng một lần
        return await self._build(result, specs, lookback, now)

    async def _build(self, result: PriceResult, specs: list[_Resolved], lookback: int, now: datetime) -> IndicatorsOutput:
        interval = result.interval
        by_date = SPEC_BY_CODE[interval].period
        tz = _market_tz(result.security.market)
        bars = result.series.bars
        n = len(bars)
        warnings: list[str] = []
        computed = [_compute_one(s, bars) for s in specs]

        if n == 0:
            warnings.append(f"Không có nến nào trong khoảng {result.start.isoformat()} đến {result.end.isoformat()}; mọi chỉ báo là null.")
        else:
            for s in specs:
                if n < s.required_bars:
                    warnings.append(f"{s.key}: cần {s.required_bars} nến, có {n}.")
                elif s.recursive and n < 3 * s.span:
                    warnings.append(
                        f"{s.key}: chỉ có {n} nến (< {3 * s.span} = 3 lần chu kỳ) nên giá trị chưa hội tụ, có thể lệch so với biểu đồ dài hơn."
                    )

        last_state: BarStateLiteral | None = None
        series_end: str | None = None
        if n:
            last_state = _compute_bar_state(bars[-1], interval, now, self._extra_holidays, result.security.market)
            series_end = _label(bars[-1], by_date, tz)
            if last_state == "in_progress":
                warnings.append(IN_PROGRESS_WARNING)
        if n and any(b.volume is None for b in bars) and any(s.name == "volume_sma" for s in specs):
            warnings.append("volume_sma: nguồn dữ liệu không có khối lượng nên chỉ báo là null.")
        warnings.extend(await self._extra_warnings(result, specs))

        def values_at(i: int) -> dict[str, Any]:
            return {c.spec.key: c.value_at(i) for c in computed}

        points: list[IndicatorPoint] = []
        for i in range(max(0, n - lookback), n):
            label = _label(bars[i], by_date, tz)
            points.append(
                IndicatorPoint(
                    date=label if by_date else None,
                    timestamp=None if by_date else label,
                    close=_r(bars[i].close),  # type: ignore[arg-type]
                    volume=_vol(bars[i]),
                    **values_at(i),
                )
            )
        if n:
            latest = IndicatorLatest(close=_r(bars[-1].close), volume=_vol(bars[-1]), **values_at(n - 1))
        else:
            latest = IndicatorLatest(close=None, volume=None, **{c.spec.key: None for c in computed})

        return IndicatorsOutput(
            series_end=series_end,
            last_bar_state=last_state,
            requested=[
                RequestedIndicator(key=s.key, name=s.name, period=s.period, params={k: v for k, v in s.params})  # type: ignore[arg-type]
                for s in specs
            ],
            latest=latest,
            points=points,
            signals=self._signals(bars, computed, lookback, by_date, tz),
            warnings=warnings,
            metadata=_metadata(result),
        )

    async def _extra_warnings(self, result: PriceResult, specs: list[_Resolved]) -> list[str]:
        """Cảnh báo bổ sung. Có `corporate_actions` thì báo các sự kiện không hưởng quyền nằm trong dữ liệu (giá chưa điều chỉnh)."""
        if result.security.market != "vn_equity" or self._corporate_actions is None or not result.series.bars or result.series.adjustment_status == "adjusted":
            return []  # giá đã điều chỉnh lùi thì ngày không hưởng quyền không làm lệch chỉ báo
        end = result.end
        start = max(result.start, end - timedelta(days=_CA_WARN_DAYS - 1))
        try:
            actions = await self._corporate_actions.get(result.security.symbol, result.security.exchange, start, end)
        except DomainError as exc:  # cảnh báo là phần phụ: lỗi SSI không được làm hỏng chỉ báo
            log.warning("Không tra được sự kiện doanh nghiệp cho cảnh báo chỉ báo: %s", exc.code)
            return []
        items = [i for i in actions.items if i.affects_price_history and i.ex_date and i.ex_date <= end.isoformat()]
        return [
            f"{i.symbol} có sự kiện {i.event_type} không hưởng quyền ngày {i.ex_date} ({i.title}); giá khung này chưa được điều chỉnh "
            "nên chỉ báo quanh ngày này có thể lệch (chỉ kiểm tra sự kiện trong 30 ngày gần nhất)."
            for i in items[:3]
        ]

    @staticmethod
    def _signals(bars: Sequence[PriceBar], computed: list[_Computed], lookback: int, by_date: bool, tz: ZoneInfo = VN_TZ) -> IndicatorSignals:
        sig = IndicatorSignals()
        n = len(bars)
        if n == 0:
            return sig
        i = n - 1
        close = bars[i].close

        for c in computed:
            if c.spec.name != "sma":
                continue
            sma_v = c.series[i]
            if sma_v is None or not math.isfinite(sma_v):
                continue
            position = "above" if close > sma_v else "below" if close < sma_v else "at"
            dist = (close / sma_v - 1.0) * 100.0 if sma_v != 0 else None
            sig.close_vs_sma[c.spec.key] = CloseVsSma(position=position, distance_pct=_r(dist))

        rsi_c = _first(computed, "rsi")
        if rsi_c is not None and rsi_c.series[i] is not None:
            v = rsi_c.series[i]
            sig.rsi_zone = "overbought" if v >= 70 else "oversold" if v <= 30 else "neutral"

        macd_c = _first(computed, "macd")
        if macd_c is not None:
            hist = macd_c.series.hist
            for j in range(n - 1, max(0, n - lookback) - 1, -1):  # từ nến mới nhất lùi dần, lấy giao cắt gần nhất
                if j < 1 or hist[j] is None or hist[j - 1] is None:
                    continue
                if hist[j - 1] <= 0 < hist[j]:
                    sig.macd_cross = MacdCross(type="bullish", at=_label(bars[j], by_date, tz))
                    break
                if hist[j - 1] >= 0 > hist[j]:
                    sig.macd_cross = MacdCross(type="bearish", at=_label(bars[j], by_date, tz))
                    break

        boll_c = _first(computed, "bollinger")
        if boll_c is not None:
            up, lo = boll_c.series.upper[i], boll_c.series.lower[i]
            if up is not None and lo is not None:
                position = "above_upper" if close > up else "below_lower" if close < lo else "inside"
                sig.bollinger_position = BollingerSignal(position=position, percent_b=_r(boll_c.series.percent_b[i]))

        vol_c = _first(computed, "volume_sma")
        if vol_c is not None:
            avg = vol_c.series[i]
            if avg is not None and avg != 0:
                sig.volume_ratio = _r(bars[i].volume / avg) if bars[i].volume is not None else None
        return sig
