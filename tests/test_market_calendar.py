from __future__ import annotations

from datetime import date, datetime, time, timedelta, timezone

import pytest

from vnstock_mcp.services import market_calendar as mc
from vnstock_mcp.core.errors import InvalidInput
from vnstock_mcp.services.market_calendar_data import HOLIDAYS, SESSION_SCHEDULE
from vnstock_mcp.infra.ssi import VN_TZ

# Thứ Sáu 27/11/2026: ngày giao dịch thường (24/11 là ngày nghỉ, 28-29/11 là cuối tuần).
FRI = date(2026, 11, 27)
SAT = date(2026, 11, 28)


def vn(day: date, hh: int, mm: int = 0, ss: int = 0) -> datetime:
    return datetime(day.year, day.month, day.day, hh, mm, ss, tzinfo=VN_TZ)


# ---------- dữ liệu ----------


def test_schedules_are_contiguous_and_within_session():
    assert set(SESSION_SCHEDULE) == {"HOSE", "HNX", "UPCOM"}
    for ex, sched in SESSION_SCHEDULE.items():
        assert sched[0].start == time(9, 0), ex
        assert sched[-1].end == time(15, 0), ex
        for a, b in zip(sched, sched[1:]):
            assert a.end == b.start, ex
        assert any(w.phase == "lunch_break" and (w.start, w.end) == (time(11, 30), time(13, 0)) for w in sched)


def test_holiday_data_sanity():
    for year, items in HOLIDAYS.items():
        for d, name in items:
            assert d.year == year
            assert name
            # Ngày nghỉ khai báo phải là ngày thường; cuối tuần luôn nghỉ, khai báo thêm là thừa.
            assert d.weekday() < 5, d
        days = [d for d, _ in items]
        assert len(days) == len(set(days))


# ---------- ngày giao dịch ----------


def test_weekend_is_not_trading_day():
    assert mc.is_trading_day(FRI)
    assert not mc.is_trading_day(SAT)
    assert not mc.is_trading_day(date(2026, 11, 29))


@pytest.mark.parametrize(
    "day",
    [
        date(2026, 1, 1),
        date(2026, 1, 2),
        date(2026, 2, 16),
        date(2026, 2, 20),
        date(2026, 4, 27),
        date(2026, 4, 30),
        date(2026, 5, 1),
        date(2026, 8, 31),
        date(2026, 9, 2),
        date(2026, 11, 24),
    ],
)
def test_holidays_are_not_trading_days(day):
    assert not mc.is_trading_day(day)
    assert mc.holiday_name(day)


def test_days_around_holidays_trade():
    # Ngày làm bù thứ Bảy không giao dịch (cuối tuần), ngày liền kề kỳ nghỉ giao dịch bình thường.
    assert mc.is_trading_day(date(2026, 2, 13))
    assert mc.is_trading_day(date(2026, 2, 23))
    assert mc.is_trading_day(date(2026, 4, 28))
    assert mc.is_trading_day(date(2026, 5, 4))
    assert mc.is_trading_day(date(2026, 11, 25))
    assert not mc.is_trading_day(date(2026, 8, 22))  # thứ Bảy làm bù
    assert not mc.is_trading_day(date(2026, 1, 10))  # thứ Bảy làm bù


def test_next_and_previous_trading_day():
    assert mc.next_trading_day(FRI) == date(2026, 11, 30)
    assert mc.next_trading_day(SAT) == date(2026, 11, 30)
    assert mc.previous_trading_day(date(2026, 11, 30)) == FRI
    assert mc.previous_trading_day(date(2026, 11, 25)) == date(2026, 11, 23)  # bỏ qua 24/11
    assert mc.next_trading_day(date(2026, 11, 23), 2) == date(2026, 11, 26)
    assert mc.previous_trading_day(date(2026, 2, 23), 2) == date(2026, 2, 12)
    with pytest.raises(ValueError):
        mc.next_trading_day(FRI, 0)
    with pytest.raises(ValueError):
        mc.previous_trading_day(FRI, 0)


def test_add_trading_days():
    assert mc.add_trading_days(FRI, 0) == FRI
    assert mc.add_trading_days(FRI, 1) == date(2026, 11, 30)
    assert mc.add_trading_days(date(2026, 11, 30), -1) == FRI
    assert mc.add_trading_days(date(2026, 2, 13), 1) == date(2026, 2, 23)  # qua Tết
    assert mc.add_trading_days(date(2026, 2, 13), 5) == date(2026, 2, 27)


def test_extra_holidays():
    extra = [date(2026, 11, 30)]
    assert mc.is_trading_day(date(2026, 11, 30))
    assert not mc.is_trading_day(date(2026, 11, 30), extra)
    assert mc.next_trading_day(FRI, extra_holidays=extra) == date(2026, 12, 1)
    assert mc.previous_trading_day(date(2026, 12, 1), extra_holidays=extra) == FRI
    assert mc.holiday_name(date(2026, 11, 30), extra) == mc.EXTRA_HOLIDAY_NAME
    assert mc.holiday_name(date(2026, 11, 30)) is None
    info = mc.phase_at(vn(date(2026, 11, 30), 10), "HOSE", extra)
    assert info.phase == "non_trading_day"
    assert info.next_phase_starts_at == vn(date(2026, 12, 1), 9)
    # T+2 từ thứ Năm 26/11 nhảy qua ngày nghỉ bổ sung 30/11: T+1 = 27/11, T+2 = 01/12 (thay vì 30/11).
    assert mc.settlement(date(2026, 11, 26)).shares_arrive_date == date(2026, 11, 30)
    assert mc.settlement(date(2026, 11, 26), extra_holidays=extra).shares_arrive_date == date(2026, 12, 1)


# ---------- phiên theo sàn ----------


# (giờ, phút, giây) -> phase mong đợi
HOSE_BOUNDARIES = [
    ((8, 59, 59), "pre_open"),
    ((9, 0, 0), "ato"),
    ((9, 14, 59), "ato"),
    ((9, 15, 0), "continuous"),
    ((11, 29, 59), "continuous"),
    ((11, 30, 0), "lunch_break"),
    ((12, 59, 59), "lunch_break"),
    ((13, 0, 0), "continuous"),
    ((14, 29, 59), "continuous"),
    ((14, 30, 0), "atc"),
    ((14, 44, 59), "atc"),
    ((14, 45, 0), "put_through"),
    ((14, 59, 59), "put_through"),
    ((15, 0, 0), "closed"),
]
HNX_BOUNDARIES = [
    ((8, 59, 59), "pre_open"),
    ((9, 0, 0), "continuous"),
    ((9, 15, 0), "continuous"),
    ((11, 29, 59), "continuous"),
    ((11, 30, 0), "lunch_break"),
    ((12, 59, 59), "lunch_break"),
    ((13, 0, 0), "continuous"),
    ((14, 30, 0), "atc"),
    ((14, 45, 0), "post_close"),
    ((14, 59, 59), "post_close"),
    ((15, 0, 0), "closed"),
]
UPCOM_BOUNDARIES = [
    ((8, 59, 59), "pre_open"),
    ((9, 0, 0), "continuous"),
    ((9, 15, 0), "continuous"),
    ((11, 29, 59), "continuous"),
    ((11, 30, 0), "lunch_break"),
    ((12, 59, 59), "lunch_break"),
    ((13, 0, 0), "continuous"),
    ((14, 30, 0), "continuous"),
    ((14, 45, 0), "continuous"),
    ((14, 59, 59), "continuous"),
    ((15, 0, 0), "closed"),
]


@pytest.mark.parametrize(
    "exchange,cases",
    [("HOSE", HOSE_BOUNDARIES), ("HNX", HNX_BOUNDARIES), ("UPCOM", UPCOM_BOUNDARIES)],
)
def test_phase_boundaries(exchange, cases):
    for (hh, mm, ss), expected in cases:
        assert mc.phase_at(vn(FRI, hh, mm, ss), exchange).phase == expected, (exchange, hh, mm, ss)


def test_phase_info_fields_hose():
    info = mc.phase_at(vn(FRI, 9, 5), "HOSE")
    assert info == mc.PhaseInfo("ato", vn(FRI, 9, 0), vn(FRI, 9, 15), "continuous", vn(FRI, 9, 15))
    info = mc.phase_at(vn(FRI, 14, 50), "HOSE")
    assert info.next_phase == "closed"
    assert info.next_phase_starts_at == vn(FRI, 15, 0)
    info = mc.phase_at(vn(FRI, 8, 0), "HOSE")
    assert info.started_at is None
    assert info.ends_at == vn(FRI, 9, 0)
    assert (info.next_phase, info.next_phase_starts_at) == ("ato", vn(FRI, 9, 0))
    assert mc.phase_at(vn(FRI, 8, 0), "HNX").next_phase == "continuous"


@pytest.mark.parametrize("exchange", ["HOSE", "HNX", "UPCOM"])
def test_lunch_break_next_phase_is_1pm(exchange):
    for hh, mm in [(11, 30), (12, 0), (12, 59)]:
        info = mc.phase_at(vn(FRI, hh, mm), exchange)
        assert info.phase == "lunch_break"
        assert info.started_at == vn(FRI, 11, 30)
        assert info.ends_at == vn(FRI, 13, 0)
        assert info.next_phase == "continuous"
        assert info.next_phase_starts_at == vn(FRI, 13, 0)


def test_closed_next_phase_is_next_trading_day_open():
    # Thứ Sáu sau 15:00: phiên kế tiếp là 09:00 thứ Hai (pre_open không tính).
    info = mc.phase_at(vn(FRI, 16, 30), "HOSE")
    assert info.phase == "closed"
    assert info.started_at == vn(FRI, 15, 0)
    assert info.ends_at is None
    assert info.next_phase == "ato"
    assert info.next_phase_starts_at == vn(date(2026, 11, 30), 9, 0)
    info = mc.phase_at(vn(FRI, 16, 30), "UPCOM")
    assert (info.next_phase, info.next_phase_starts_at) == ("continuous", vn(date(2026, 11, 30), 9, 0))
    # Thứ Hai 23/11 sau 15:00: bỏ qua ngày nghỉ 24/11, mở lại 25/11.
    info = mc.phase_at(vn(date(2026, 11, 23), 15, 0), "HNX")
    assert info.next_phase_starts_at == vn(date(2026, 11, 25), 9, 0)


@pytest.mark.parametrize("day", [SAT, date(2026, 11, 29), date(2026, 11, 24), date(2026, 2, 18)])
def test_non_trading_day_phase(day):
    info = mc.phase_at(vn(day, 10, 0), "HOSE")
    assert info.phase == "non_trading_day"
    assert info.started_at is None and info.ends_at is None
    assert info.next_phase == "ato"
    expected = mc.next_trading_day(day)
    assert info.next_phase_starts_at == vn(expected, 9, 0)
    assert mc.phase_at(vn(day, 10, 0), "UPCOM").next_phase == "continuous"


def test_holiday_next_phase_skips_tet():
    info = mc.phase_at(vn(date(2026, 2, 17), 11, 0), "HOSE")
    assert info.phase == "non_trading_day"
    assert info.next_phase_starts_at == vn(date(2026, 2, 23), 9, 0)


def test_exchange_is_case_insensitive_and_validated():
    assert mc.phase_at(vn(FRI, 10), "hose").phase == "continuous"
    with pytest.raises(InvalidInput) as exc:
        mc.phase_at(vn(FRI, 10), "NYSE")
    assert exc.value.details["available"] == ["HNX", "HOSE", "UPCOM"]


# ---------- múi giờ ----------


def test_naive_now_is_rejected():
    naive = datetime(2026, 11, 27, 10, 0)
    with pytest.raises(ValueError):
        mc.phase_at(naive, "HOSE")
    with pytest.raises(ValueError):
        mc.last_closed_session(naive)
    with pytest.raises(ValueError):
        mc.bar_state(FRI, naive)
    with pytest.raises(ValueError):
        mc.market_session_snapshot(naive)


def test_utc_now_is_converted_to_vietnam_time():
    # 03:30 UTC = 10:30 +07 thứ Sáu: đang khớp liên tục.
    now = datetime(2026, 11, 27, 3, 30, tzinfo=timezone.utc)
    info = mc.phase_at(now, "HOSE")
    assert info.phase == "continuous"
    assert info.ends_at == vn(FRI, 11, 30)
    assert info.ends_at.tzinfo == VN_TZ
    # 07:59 UTC = 14:59 +07 chưa đóng cửa; 08:00 UTC = 15:00 +07 đã đóng cửa.
    assert mc.phase_at(datetime(2026, 11, 27, 7, 59, 59, tzinfo=timezone.utc), "UPCOM").phase == "continuous"
    assert mc.phase_at(datetime(2026, 11, 27, 8, 0, tzinfo=timezone.utc), "UPCOM").phase == "closed"
    # 17:30 UTC thứ Sáu = 00:30 +07 thứ Bảy: ngày không giao dịch (khác với ngày UTC).
    assert mc.phase_at(datetime(2026, 11, 27, 17, 30, tzinfo=timezone.utc), "HOSE").phase == "non_trading_day"
    # 22:30 UTC thứ Năm = 05:30 +07 thứ Sáu: trước giờ mở cửa.
    assert mc.phase_at(datetime(2026, 11, 26, 22, 30, tzinfo=timezone.utc), "HOSE").phase == "pre_open"
    # Múi giờ khác cũng được quy đổi (UTC-5 15:00 thứ Năm = 03:00 +07 thứ Sáu).
    est = timezone(timedelta(hours=-5))
    assert mc.phase_at(datetime(2026, 11, 26, 15, 0, tzinfo=est), "HOSE").phase == "pre_open"


# ---------- phiên đã đóng và trạng thái nến ----------


def test_last_closed_session():
    assert mc.last_closed_session(vn(FRI, 14, 59, 59)) == date(2026, 11, 26)
    assert mc.last_closed_session(vn(FRI, 15, 0)) == FRI
    assert mc.last_closed_session(vn(FRI, 23, 0)) == FRI
    assert mc.last_closed_session(vn(SAT, 10, 0)) == FRI
    assert mc.last_closed_session(vn(date(2026, 11, 30), 8, 0)) == FRI
    # Sau ngày nghỉ 24/11: sáng 25/11 phiên đóng gần nhất là 23/11.
    assert mc.last_closed_session(vn(date(2026, 11, 25), 10, 0)) == date(2026, 11, 23)
    assert mc.last_closed_session(vn(date(2026, 11, 24), 16, 0)) == date(2026, 11, 23)
    # UTC
    assert mc.last_closed_session(datetime(2026, 11, 27, 8, 0, tzinfo=timezone.utc)) == FRI


def test_bar_state():
    assert mc.bar_state(FRI, vn(FRI, 10, 0)) == "in_progress"
    assert mc.bar_state(FRI, vn(FRI, 14, 59, 59)) == "in_progress"
    assert mc.bar_state(FRI, vn(FRI, 15, 0)) == "final"
    assert mc.bar_state(date(2026, 11, 26), vn(FRI, 10, 0)) == "final"
    # Hôm nay không phải ngày giao dịch: không có nến đang chạy.
    assert mc.bar_state(SAT, vn(SAT, 10, 0)) == "final"
    assert mc.bar_state(date(2026, 11, 24), vn(date(2026, 11, 24), 10, 0)) == "final"
    assert mc.bar_state(FRI, datetime(2026, 11, 27, 3, 0, tzinfo=timezone.utc)) == "in_progress"
    # Mốc chốt có thể dời muộn hơn 15:00 nếu nguồn dữ liệu chốt muộn.
    assert mc.bar_state(FRI, vn(FRI, 15, 10), final_after=time(15, 30)) == "in_progress"
    assert mc.bar_state(FRI, vn(FRI, 15, 30), final_after=time(15, 30)) == "final"


# ---------- thanh toán T+2 ----------


def test_settlement_over_weekend():
    s = mc.settlement(date(2026, 11, 26))  # thứ Năm
    assert s.trade_date == date(2026, 11, 26)
    assert s.shares_arrive_date == date(2026, 11, 30)  # thứ Hai
    assert s.cash_from_sale_date == date(2026, 11, 30)
    assert s.shares_sellable_from == vn(date(2026, 11, 30), 13, 0)
    assert mc.settlement(FRI).shares_arrive_date == date(2026, 12, 1)
    assert mc.settlement(date(2026, 11, 23)).shares_arrive_date == date(2026, 11, 26)  # qua ngày nghỉ 24/11


def test_settlement_over_tet():
    # Thứ Sáu 13/02/2026: nghỉ Tết 16-20/02, T+1 = 23/02, T+2 = 24/02.
    assert mc.settlement(date(2026, 2, 13)).shares_arrive_date == date(2026, 2, 24)
    # Thứ Năm 12/02/2026: T+1 = 13/02, T+2 = 23/02.
    assert mc.settlement(date(2026, 2, 12)).shares_arrive_date == date(2026, 2, 23)


def test_settlement_parameters():
    s = mc.settlement(date(2026, 11, 26), cycle_days=1, sellable_time="09:00")
    assert s.shares_arrive_date == FRI
    assert s.shares_sellable_from == vn(FRI, 9, 0)
    assert mc.settlement(date(2026, 11, 26), sellable_time=time(9, 30)).shares_sellable_from == vn(date(2026, 11, 30), 9, 30)
    assert mc.settlement(FRI, cycle_days=0).shares_arrive_date == FRI
    with pytest.raises(InvalidInput):
        mc.settlement(FRI, sellable_time="1pm")
    with pytest.raises(InvalidInput):
        mc.settlement(FRI, cycle_days=-1)


@pytest.mark.parametrize("day", [SAT, date(2026, 11, 24), date(2026, 2, 18)])
def test_settlement_rejects_non_trading_day(day):
    with pytest.raises(InvalidInput) as exc:
        mc.settlement(day)
    assert exc.value.code == "INVALID_INPUT"
    assert exc.value.details["next_trading_day"] == mc.next_trading_day(day).isoformat()


# ---------- phạm vi lịch ----------


def test_calendar_covered_until_matches_data():
    latest = max(y for y, items in HOLIDAYS.items() if items)
    assert mc.calendar_covered_until() == date(latest, 12, 31)
    assert mc.calendar_covers(mc.calendar_covered_until())
    assert not mc.calendar_covers(mc.calendar_covered_until() + timedelta(days=1))


def test_year_outside_holidays_still_works_but_is_incomplete():
    beyond = mc.calendar_covered_until() + timedelta(days=1)
    # Tìm một ngày thường (thứ Hai) sau mốc lịch.
    monday = beyond + timedelta(days=(7 - beyond.weekday()) % 7)
    assert monday.weekday() == 0
    assert mc.is_trading_day(monday)  # vẫn coi mọi ngày thường là ngày giao dịch
    assert mc.next_trading_day(monday) == monday + timedelta(days=1)
    assert mc.phase_at(vn(monday, 10), "HOSE").phase == "continuous"
    snap = mc.market_session_snapshot(vn(monday, 10))
    assert snap.holiday_calendar_complete is False
    assert snap.holiday_calendar_covered_until == mc.calendar_covered_until()


# ---------- snapshot cho tool ----------


def test_snapshot_trading_day_midsession():
    snap = mc.market_session_snapshot(vn(FRI, 10, 0))
    assert snap.now == vn(FRI, 10, 0)
    assert snap.is_trading_day
    assert snap.holiday_name is None
    assert [e.exchange for e in snap.exchanges] == ["HOSE", "HNX", "UPCOM"]
    hose = snap.exchanges[0]
    assert hose.phase == "continuous"
    assert hose.phase_label_vi == "Khớp lệnh liên tục"
    assert hose.phase_ends_at == vn(FRI, 11, 30)
    assert hose.next_phase == "lunch_break"
    assert hose.next_phase_label_vi == "Nghỉ trưa"
    assert snap.previous_trading_day == date(2026, 11, 26)
    assert snap.next_trading_day == date(2026, 11, 30)
    assert snap.last_closed_session == date(2026, 11, 26)
    assert snap.today_bar_state == "in_progress"
    assert snap.settlement.trade_date == FRI  # mặc định: hôm nay là ngày giao dịch
    assert snap.settlement.shares_arrive_date == date(2026, 12, 1)
    assert snap.holiday_calendar_complete is True
    assert snap.holiday_calendar_covered_until == mc.calendar_covered_until()


def test_snapshot_non_trading_day_defaults_to_next_trading_day():
    snap = mc.market_session_snapshot(vn(SAT, 10, 0))
    assert not snap.is_trading_day
    assert snap.settlement.trade_date == date(2026, 11, 30)
    assert snap.today_bar_state == "final"
    assert snap.last_closed_session == FRI
    assert snap.previous_trading_day == FRI
    assert all(e.phase == "non_trading_day" for e in snap.exchanges)
    assert all(e.phase_label_vi == "Ngày nghỉ giao dịch" for e in snap.exchanges)
    assert snap.exchanges[0].next_phase_starts_at == vn(date(2026, 11, 30), 9, 0)


def test_snapshot_holiday_name_and_extra_holidays():
    snap = mc.market_session_snapshot(vn(date(2026, 11, 24), 10, 0))
    assert not snap.is_trading_day
    assert snap.holiday_name == "Ngày Văn hóa Việt Nam"
    assert snap.settlement.trade_date == date(2026, 11, 25)
    snap = mc.market_session_snapshot(vn(date(2026, 11, 30), 10, 0), extra_holidays=[date(2026, 11, 30)])
    assert not snap.is_trading_day
    assert snap.holiday_name == mc.EXTRA_HOLIDAY_NAME
    assert snap.next_trading_day == date(2026, 12, 1)


def test_snapshot_trade_date_and_settings():
    snap = mc.market_session_snapshot(
        vn(FRI, 16, 0), trade_date=date(2026, 11, 26), settlement_cycle_days=2, shares_sellable_time="13:00"
    )
    assert snap.settlement.shares_arrive_date == date(2026, 11, 30)
    assert snap.last_closed_session == FRI
    assert snap.today_bar_state == "final"
    snap = mc.market_session_snapshot(vn(FRI, 16, 0), settlement_cycle_days=1, shares_sellable_time="09:00")
    assert snap.settlement.shares_sellable_from == vn(date(2026, 11, 30), 9, 0)
    with pytest.raises(InvalidInput):
        mc.market_session_snapshot(vn(FRI, 16, 0), trade_date=SAT)


def test_snapshot_utc_now():
    snap = mc.market_session_snapshot(datetime(2026, 11, 27, 5, 15, tzinfo=timezone.utc))  # 12:15 +07
    assert snap.now == vn(FRI, 12, 15)
    assert snap.now.utcoffset() == timedelta(hours=7)
    assert {e.phase for e in snap.exchanges} == {"lunch_break"}
    assert {e.next_phase_starts_at for e in snap.exchanges} == {vn(FRI, 13, 0)}


def test_phase_labels_cover_all_phases():
    phases = {w.phase for sched in SESSION_SCHEDULE.values() for w in sched} | {"pre_open", "closed", "non_trading_day"}
    for p in phases:
        assert mc.phase_label_vi(p) != p
    assert mc.phase_label_vi("unknown_phase") == "unknown_phase"


def test_settings_defaults_and_env_json(monkeypatch):
    from vnstock_mcp.core.config import Settings

    s = Settings(_env_file=None)
    assert s.market_extra_holidays == []
    assert s.settlement_cycle_days == 2
    assert s.shares_sellable_time == "13:00"
    monkeypatch.setenv("MARKET_EXTRA_HOLIDAYS", '["2026-12-07", "2026-12-08"]')
    s = Settings(_env_file=None)
    assert s.market_extra_holidays == [date(2026, 12, 7), date(2026, 12, 8)]
