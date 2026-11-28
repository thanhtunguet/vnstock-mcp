"""Thư viện chỉ báo kỹ thuật bằng Python thuần (không pandas, không numpy).

Quy ước chung
-------------
- Đầu vào là ``Sequence[float]`` (hoặc các chuỗi high/low/close) và không được chứa ``None``.
- Đầu ra là ``list[float | None]`` có **cùng độ dài** với đầu vào; ``None`` ở giai đoạn khởi động.
- Chuỗi ngắn hơn số điểm tối thiểu của chỉ báo thì toàn bộ đầu ra là ``None``.
- Chu kỳ ``n <= 0`` (hoặc không phải số nguyên) ném ``ValueError``.
- Không bao giờ chia cho 0: các trường hợp suy biến (giá đi ngang) có quy ước riêng, ghi ở từng hàm.

Các quy ước dưới đây bám theo ``docs/plans/agent-investing-tools.md`` (WP6a) và được đối chiếu với
``tests/fixtures/indicators_reference.csv``.
"""

from __future__ import annotations

import math
from collections.abc import Sequence
from dataclasses import dataclass

__all__ = [
    "MacdResult",
    "BollingerResult",
    "sma",
    "ema",
    "rsi",
    "macd",
    "bollinger",
    "atr",
    "volume_sma",
]


@dataclass(frozen=True)
class MacdResult:
    """Kết quả của :func:`macd`: ba danh sách cùng độ dài với đầu vào.

    - ``macd``: ``ema(fast) - ema(slow)``, hợp lệ từ chỉ số ``slow - 1``.
    - ``signal``: ``ema(macd, signal)`` tính trên phần ``macd`` khác ``None``, hợp lệ từ chỉ số ``slow + signal - 2``.
    - ``hist``: ``macd - signal``, ``None`` ở nơi ``signal`` là ``None``.
    """

    macd: list[float | None]
    signal: list[float | None]
    hist: list[float | None]


@dataclass(frozen=True)
class BollingerResult:
    """Kết quả của :func:`bollinger`: năm danh sách cùng độ dài với đầu vào.

    - ``middle``: SMA n.
    - ``upper`` / ``lower``: ``middle ± k × độ lệch chuẩn tổng thể`` (ddof=0).
    - ``percent_b``: ``(close - lower) / (upper - lower)``. Khi độ lệch chuẩn bằng 0 (n giá đóng cửa bằng nhau)
      thì ``close == middle`` nên quy ước ``percent_b = 0.5``.
    - ``bandwidth``: ``(upper - lower) / middle``. Bằng 0 khi độ lệch chuẩn bằng 0; ``None`` khi ``middle == 0``.
    """

    middle: list[float | None]
    upper: list[float | None]
    lower: list[float | None]
    percent_b: list[float | None]
    bandwidth: list[float | None]


def _check_period(n: int, name: str = "n") -> None:
    if isinstance(n, bool) or not isinstance(n, int) or n <= 0:
        raise ValueError(f"{name} phải là số nguyên dương, nhận {n!r}")


def sma(values: Sequence[float], n: int) -> list[float | None]:
    """Trung bình cộng của n giá trị gần nhất.

    ``None`` ở các chỉ số ``< n - 1``. Chuỗi ngắn hơn n thì toàn ``None``.
    """
    _check_period(n)
    out: list[float | None] = [None] * len(values)
    for i in range(n - 1, len(values)):
        out[i] = math.fsum(values[i - n + 1 : i + 1]) / n
    return out


def ema(values: Sequence[float], n: int) -> list[float | None]:
    """Trung bình động hàm mũ với ``α = 2 / (n + 1)``.

    Giá trị đầu tiên (chỉ số ``n - 1``) là SMA của n giá trị đầu; sau đó ``ema = ema_trước + α × (x - ema_trước)``.
    ``None`` ở các chỉ số ``< n - 1``.
    """
    _check_period(n)
    out: list[float | None] = [None] * len(values)
    if len(values) < n:
        return out
    alpha = 2.0 / (n + 1)
    prev = math.fsum(values[:n]) / n
    out[n - 1] = prev
    for i in range(n, len(values)):
        prev = prev + alpha * (values[i] - prev)
        out[i] = prev
    return out


def rsi(close: Sequence[float], n: int = 14) -> list[float | None]:
    """Chỉ số sức mạnh tương đối (RSI) với làm mượt Wilder (RMA).

    Trung bình tăng/giảm ban đầu là trung bình của n mức tăng/giảm đầu tiên (cần n + 1 giá, hợp lệ từ chỉ số ``n``);
    sau đó ``avg = (avg × (n - 1) + x) / n``. ``RSI = 100 - 100 / (1 + avg_gain / avg_loss)``.

    Quy ước suy biến: ``avg_loss == 0`` và ``avg_gain > 0`` thì RSI = 100; ``avg_gain == avg_loss == 0``
    (giá đi ngang) thì RSI = 50.
    """
    _check_period(n)
    out: list[float | None] = [None] * len(close)
    if len(close) < n + 1:
        return out
    gains = [0.0] * len(close)
    losses = [0.0] * len(close)
    for i in range(1, len(close)):
        d = close[i] - close[i - 1]
        if d > 0:
            gains[i] = d
        else:
            losses[i] = -d
    avg_gain = math.fsum(gains[1 : n + 1]) / n
    avg_loss = math.fsum(losses[1 : n + 1]) / n
    out[n] = _rsi_value(avg_gain, avg_loss)
    for i in range(n + 1, len(close)):
        avg_gain = (avg_gain * (n - 1) + gains[i]) / n
        avg_loss = (avg_loss * (n - 1) + losses[i]) / n
        out[i] = _rsi_value(avg_gain, avg_loss)
    return out


def _rsi_value(avg_gain: float, avg_loss: float) -> float:
    if avg_loss == 0:
        return 50.0 if avg_gain == 0 else 100.0
    return 100.0 - 100.0 / (1.0 + avg_gain / avg_loss)


def macd(close: Sequence[float], fast: int = 12, slow: int = 26, signal: int = 9) -> MacdResult:
    """MACD: ``macd = ema(fast) - ema(slow)``, ``signal = ema(macd, signal)``, ``hist = macd - signal``.

    ``signal`` được tính **chỉ trên các giá trị macd khác ``None``** (hạt giống là SMA của ``signal`` giá trị macd đầu),
    rồi đặt lại đúng chỉ số trong chuỗi gốc. Trả về :class:`MacdResult` (các danh sách cùng độ dài với ``close``).
    """
    _check_period(fast, "fast")
    _check_period(slow, "slow")
    _check_period(signal, "signal")
    fast_ema = ema(close, fast)
    slow_ema = ema(close, slow)
    macd_line: list[float | None] = [
        f - s if f is not None and s is not None else None for f, s in zip(fast_ema, slow_ema)
    ]
    first = next((i for i, v in enumerate(macd_line) if v is not None), None)
    signal_line: list[float | None] = [None] * len(close)
    if first is not None:
        valid = [v for v in macd_line[first:] if v is not None]
        for offset, v in enumerate(ema(valid, signal)):
            signal_line[first + offset] = v
    hist: list[float | None] = [
        m - s if m is not None and s is not None else None for m, s in zip(macd_line, signal_line)
    ]
    return MacdResult(macd=macd_line, signal=signal_line, hist=hist)


def bollinger(close: Sequence[float], n: int = 20, k: float = 2.0) -> BollingerResult:
    """Dải Bollinger: đường giữa SMA n, độ lệch chuẩn tổng thể (ddof=0), cộng ``%b`` và ``bandwidth``.

    Xem :class:`BollingerResult` cho quy ước khi độ lệch chuẩn bằng 0 (cửa sổ n giá bằng nhau):
    ``percent_b = 0.5``, ``bandwidth = 0``.
    """
    _check_period(n)
    size = len(close)
    middle: list[float | None] = [None] * size
    upper: list[float | None] = [None] * size
    lower: list[float | None] = [None] * size
    percent_b: list[float | None] = [None] * size
    bandwidth: list[float | None] = [None] * size
    for i in range(n - 1, size):
        window = close[i - n + 1 : i + 1]
        mean = math.fsum(window) / n
        if min(window) == max(window):
            # Tránh sai số làm tròn sinh độ lệch chuẩn giả khi giá đi ngang.
            mean = float(window[0])
            std = 0.0
        else:
            std = math.sqrt(math.fsum((x - mean) ** 2 for x in window) / n)
        up = mean + k * std
        lo = mean - k * std
        middle[i], upper[i], lower[i] = mean, up, lo
        width = up - lo
        percent_b[i] = (close[i] - lo) / width if width != 0 else 0.5
        bandwidth[i] = width / mean if mean != 0 else None
    return BollingerResult(middle, upper, lower, percent_b, bandwidth)


def atr(high: Sequence[float], low: Sequence[float], close: Sequence[float], n: int = 14) -> list[float | None]:
    """Biên độ thực trung bình (ATR) với làm mượt Wilder.

    True range: ``max(high - low, |high - close_trước|, |low - close_trước|)``; nến đầu tiên không có close trước
    nên ``TR = high - low``. ATR đầu tiên (chỉ số ``n - 1``) là trung bình n TR đầu, sau đó
    ``atr = (atr × (n - 1) + TR) / n``. Ba chuỗi đầu vào phải cùng độ dài, nếu không ném ``ValueError``.
    """
    _check_period(n)
    if not (len(high) == len(low) == len(close)):
        raise ValueError("high, low, close phải cùng độ dài")
    size = len(close)
    out: list[float | None] = [None] * size
    if size < n:
        return out
    tr = [high[0] - low[0]]
    for i in range(1, size):
        tr.append(max(high[i] - low[i], abs(high[i] - close[i - 1]), abs(low[i] - close[i - 1])))
    prev = math.fsum(tr[:n]) / n
    out[n - 1] = prev
    for i in range(n, size):
        prev = (prev * (n - 1) + tr[i]) / n
        out[i] = prev
    return out


def volume_sma(volume: Sequence[float], n: int = 20) -> list[float | None]:
    """SMA của khối lượng (giống :func:`sma`, mặc định n = 20)."""
    return sma(volume, n)
