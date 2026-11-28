"""Lịch thị trường chứng khoán Việt Nam: ngày giao dịch, phiên đang chạy, trạng thái nến và thanh toán T+n.

Mọi hàm là hàm thuần: thời điểm (`now`) và ngày (`day`) luôn do người gọi truyền vào, không có đồng hồ ẩn.
`now` phải có múi giờ (naive raise ValueError) và được quy đổi sang Asia/Ho_Chi_Minh.
Ngày nghỉ đột xuất cấu hình qua tham số `extra_holidays` (xem `Settings.market_extra_holidays`).
Khi `day` nằm ngoài các năm có trong `HOLIDAYS`, hàm vẫn chạy (mọi ngày thường là ngày giao dịch)
và `market_session_snapshot` đặt `holiday_calendar_complete=False`.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from typing import Iterable, Literal

from vnstock_mcp.core.errors import InvalidInput
from vnstock_mcp.services.market_calendar_data import HOLIDAYS, SESSION_SCHEDULE, Window
from vnstock_mcp.infra.ssi import VN_TZ

BarState = Literal["final", "in_progress"]

MARKET_CLOSE = time(15, 0)

# Nhãn tiếng Việt cho từng phase, dùng cho output `get_market_session`.
PHASE_LABELS_VI: dict[str, str] = {
    "pre_open": "Trước giờ mở cửa",
    "ato": "Khớp lệnh định kỳ mở cửa (ATO)",
    "continuous": "Khớp lệnh liên tục",
    "lunch_break": "Nghỉ trưa",
    "atc": "Khớp lệnh định kỳ đóng cửa (ATC)",
    "put_through": "Giao dịch thỏa thuận (sau ATC)",
    "post_close": "Khớp lệnh sau giờ",
    "closed": "Đã đóng cửa",
    "non_trading_day": "Ngày nghỉ giao dịch",
}

EXTRA_HOLIDAY_NAME = "Ngày nghỉ bổ sung (cấu hình)"

_HOLIDAY_NAMES: dict[date, str] = {d: name for items in HOLIDAYS.values() for d, name in items}
_MAX_SCAN_DAYS = 366  # chặn vòng lặp khi tìm ngày giao dịch kế tiếp/trước đó


@dataclass(frozen=True)
class PhaseInfo:
    """Phiên của một sàn tại một thời điểm.

    `started_at`/`ends_at` là None khi không có mốc xác định: `pre_open` không có mốc bắt đầu, còn `closed` và
    `non_trading_day` không có mốc kết thúc (xem `next_phase_starts_at`). `pre_open` không tính là phiên kế tiếp:
    sau `closed`/`non_trading_day`, phiên kế tiếp là phiên đầu tiên của ngày giao dịch kế tiếp, lúc 09:00.
    """

    phase: str
    started_at: datetime | None
    ends_at: datetime | None
    next_phase: str
    next_phase_starts_at: datetime


@dataclass(frozen=True)
class Settlement:
    """Thanh toán của lệnh khớp trong `trade_date` (đơn vị ngày giao dịch)."""

    trade_date: date
    shares_arrive_date: date  # cổ phiếu mua về tài khoản: T+n
    shares_sellable_from: datetime  # từ lúc này cổ phiếu mua về mới bán được (T+n, `shares_sellable_time`)
    cash_from_sale_date: date  # tiền bán về tài khoản: T+n


@dataclass(frozen=True)
class ExchangeSession:
    exchange: str
    phase: str
    phase_label_vi: str
    phase_ends_at: datetime | None
    next_phase: str
    next_phase_label_vi: str
    next_phase_starts_at: datetime


@dataclass(frozen=True)
class MarketSessionSnapshot:
    """Dữ liệu tổng hợp cho tool `get_market_session`."""

    now: datetime
    is_trading_day: bool
    holiday_name: str | None  # tên ngày nghỉ nếu hôm nay là ngày lễ; None với cuối tuần hoặc ngày giao dịch
    exchanges: tuple[ExchangeSession, ...]
    previous_trading_day: date
    next_trading_day: date
    last_closed_session: date
    today_bar_state: BarState
    settlement: Settlement
    holiday_calendar_complete: bool
    holiday_calendar_covered_until: date


def _holiday_set(extra_holidays: Iterable[date]) -> frozenset[date]:
    return frozenset(_HOLIDAY_NAMES) | frozenset(extra_holidays)


def _to_vn(now: datetime) -> datetime:
    if now.tzinfo is None or now.utcoffset() is None:
        raise ValueError("`now` phải có múi giờ (aware datetime)")
    return now.astimezone(VN_TZ)


def _at(day: date, t: time) -> datetime:
    return datetime.combine(day, t, tzinfo=VN_TZ)


def _is_td(day: date, holidays: frozenset[date]) -> bool:
    return day.weekday() < 5 and day not in holidays


def _step(day: date, n: int, holidays: frozenset[date]) -> date:
    """Đi n ngày giao dịch (n > 0 tiến, n < 0 lùi, n = 0 giữ nguyên)."""
    direction = 1 if n > 0 else -1
    remaining = abs(n)
    cur = day
    while remaining:
        for _ in range(_MAX_SCAN_DAYS):
            cur += timedelta(days=direction)
            if _is_td(cur, holidays):
                break
        else:  # pragma: no cover - chỉ xảy ra nếu cả năm bị khai báo là ngày nghỉ
            raise ValueError("không tìm thấy ngày giao dịch trong 366 ngày")
        remaining -= 1
    return cur


def _schedule(exchange: str) -> tuple[Window, ...]:
    key = exchange.strip().upper() if isinstance(exchange, str) else exchange
    try:
        return SESSION_SCHEDULE[key]
    except KeyError:
        raise InvalidInput(
            f"Sàn không hợp lệ: {exchange!r}", details={"available": sorted(SESSION_SCHEDULE)}
        ) from None


def _parse_hhmm(value: str) -> time:
    try:
        hh, mm = value.strip().split(":")
        return time(int(hh), int(mm))
    except (ValueError, AttributeError):
        raise InvalidInput(f"Giờ không hợp lệ (cần HH:MM): {value!r}") from None


def phase_label_vi(phase: str) -> str:
    """Nhãn tiếng Việt của phase; phase lạ trả lại chính mã đó."""
    return PHASE_LABELS_VI.get(phase, phase)


def is_trading_day(day: date, extra_holidays: Iterable[date] = ()) -> bool:
    """Thứ Hai-Sáu và không thuộc ngày nghỉ (HOLIDAYS hoặc extra_holidays)."""
    return _is_td(day, _holiday_set(extra_holidays))


def holiday_name(day: date, extra_holidays: Iterable[date] = ()) -> str | None:
    """Tên ngày nghỉ lễ của `day`; None nếu không phải ngày lễ (cuối tuần cũng trả None)."""
    if day in _HOLIDAY_NAMES:
        return _HOLIDAY_NAMES[day]
    return EXTRA_HOLIDAY_NAME if day in frozenset(extra_holidays) else None


def next_trading_day(day: date, n: int = 1, extra_holidays: Iterable[date] = ()) -> date:
    """Ngày giao dịch thứ n (n >= 1) sau `day` (không tính `day`)."""
    if n < 1:
        raise ValueError("n phải >= 1")
    return _step(day, n, _holiday_set(extra_holidays))


def previous_trading_day(day: date, n: int = 1, extra_holidays: Iterable[date] = ()) -> date:
    """Ngày giao dịch thứ n (n >= 1) trước `day` (không tính `day`)."""
    if n < 1:
        raise ValueError("n phải >= 1")
    return _step(day, -n, _holiday_set(extra_holidays))


def add_trading_days(day: date, n: int, extra_holidays: Iterable[date] = ()) -> date:
    """Cộng n ngày giao dịch (n âm là lùi, n = 0 trả lại `day`). Không tính `day` khi n khác 0."""
    return _step(day, n, _holiday_set(extra_holidays))


def calendar_covered_until() -> date:
    """Ngày cuối cùng của năm muộn nhất có dữ liệu ngày nghỉ trong HOLIDAYS."""
    years = [y for y, items in HOLIDAYS.items() if items]
    return date(max(years), 12, 31)


def calendar_covered_from() -> date:
    """Ngày đầu tiên của năm sớm nhất có dữ liệu ngày nghỉ trong HOLIDAYS."""
    years = [y for y, items in HOLIDAYS.items() if items]
    return date(min(years), 1, 1)


def calendar_covers(day: date) -> bool:
    """`day` nằm trong các năm có dữ liệu ngày nghỉ (nếu không, lịch ngày lễ chưa đầy đủ)."""
    return calendar_covered_from() <= day <= calendar_covered_until()


def phase_at(now: datetime, exchange: str, extra_holidays: Iterable[date] = ()) -> PhaseInfo:
    """Phiên của `exchange` (HOSE/HNX/UPCOM) tại `now`. Mốc biên nửa mở: tại đúng 15:00 đã là `closed`."""
    now = _to_vn(now)
    sched = _schedule(exchange)
    holidays = _holiday_set(extra_holidays)
    day, t = now.date(), now.time()
    first, last = sched[0], sched[-1]

    if not _is_td(day, holidays):
        nxt = _step(day, 1, holidays)
        return PhaseInfo("non_trading_day", None, None, first.phase, _at(nxt, first.start))
    if t < first.start:
        return PhaseInfo("pre_open", None, _at(day, first.start), first.phase, _at(day, first.start))
    for i, w in enumerate(sched):
        if w.start <= t < w.end:
            if i + 1 < len(sched):
                nxt_phase = sched[i + 1].phase
            else:
                nxt_phase = "closed"
            return PhaseInfo(w.phase, _at(day, w.start), _at(day, w.end), nxt_phase, _at(day, w.end))
    # t >= giờ đóng cửa
    nxt = _step(day, 1, holidays)
    return PhaseInfo("closed", _at(day, last.end), None, first.phase, _at(nxt, first.start))


def last_closed_session(now: datetime, extra_holidays: Iterable[date] = ()) -> date:
    """Ngày giao dịch gần nhất đã qua 15:00 (hôm nay nếu hôm nay là ngày giao dịch và đã qua 15:00)."""
    now = _to_vn(now)
    holidays = _holiday_set(extra_holidays)
    day = now.date()
    if _is_td(day, holidays) and now.time() >= MARKET_CLOSE:
        return day
    return _step(day, -1, holidays)


def bar_state(
    bar_date: date,
    now: datetime,
    extra_holidays: Iterable[date] = (),
    final_after: time = MARKET_CLOSE,
) -> BarState:
    """`in_progress` khi `bar_date` là hôm nay, hôm nay là ngày giao dịch và chưa tới `final_after` (mặc định 15:00)."""
    now = _to_vn(now)
    if bar_date != now.date():
        return "final"
    if not is_trading_day(bar_date, extra_holidays):
        return "final"
    return "in_progress" if now.time() < final_after else "final"


def settlement(
    trade_date: date,
    cycle_days: int = 2,
    sellable_time: str | time = "13:00",
    extra_holidays: Iterable[date] = (),
) -> Settlement:
    """Thanh toán T+`cycle_days` của lệnh khớp ngày `trade_date`; raise InvalidInput nếu đó không phải ngày giao dịch."""
    holidays = _holiday_set(extra_holidays)
    if not _is_td(trade_date, holidays):
        raise InvalidInput(
            f"{trade_date.isoformat()} không phải ngày giao dịch",
            details={"trade_date": trade_date.isoformat(), "next_trading_day": _step(trade_date, 1, holidays).isoformat()},
        )
    if cycle_days < 0:
        raise InvalidInput(f"Chu kỳ thanh toán không hợp lệ: {cycle_days}")
    sell_t = sellable_time if isinstance(sellable_time, time) else _parse_hhmm(sellable_time)
    arrive = _step(trade_date, cycle_days, holidays)
    return Settlement(
        trade_date=trade_date,
        shares_arrive_date=arrive,
        shares_sellable_from=_at(arrive, sell_t),
        cash_from_sale_date=arrive,
    )


def market_session_snapshot(
    now: datetime,
    trade_date: date | None = None,
    extra_holidays: Iterable[date] = (),
    settlement_cycle_days: int = 2,
    shares_sellable_time: str = "13:00",
) -> MarketSessionSnapshot:
    """Gom dữ liệu cho `get_market_session`.

    `trade_date` mặc định là hôm nay nếu hôm nay là ngày giao dịch, ngược lại là ngày giao dịch kế tiếp.
    Raise InvalidInput nếu `trade_date` truyền vào không phải ngày giao dịch.
    """
    now = _to_vn(now)
    extra = tuple(extra_holidays)
    holidays = _holiday_set(extra)
    today = now.date()
    today_td = _is_td(today, holidays)
    nxt = _step(today, 1, holidays)
    prev = _step(today, -1, holidays)
    if trade_date is None:
        trade_date = today if today_td else nxt
    settle = settlement(trade_date, settlement_cycle_days, shares_sellable_time, extra)

    exchanges = []
    for ex in SESSION_SCHEDULE:
        info = phase_at(now, ex, extra)
        exchanges.append(
            ExchangeSession(
                exchange=ex,
                phase=info.phase,
                phase_label_vi=phase_label_vi(info.phase),
                phase_ends_at=info.ends_at,
                next_phase=info.next_phase,
                next_phase_label_vi=phase_label_vi(info.next_phase),
                next_phase_starts_at=info.next_phase_starts_at,
            )
        )

    # Lịch ngày lễ đầy đủ khi mọi ngày dùng để tính đều nằm trong các năm đã khai báo.
    used = (prev, today, nxt, trade_date, settle.cash_from_sale_date)
    complete = all(calendar_covers(d) for d in used)
    return MarketSessionSnapshot(
        now=now,
        is_trading_day=today_td,
        holiday_name=holiday_name(today, extra),
        exchanges=tuple(exchanges),
        previous_trading_day=prev,
        next_trading_day=nxt,
        last_closed_session=last_closed_session(now, extra),
        today_bar_state=bar_state(today, now, extra),
        settlement=settle,
        holiday_calendar_complete=complete,
        holiday_calendar_covered_until=calendar_covered_until(),
    )
