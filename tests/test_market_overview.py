from datetime import date, datetime

import pytest

from vnstock_mcp.core.errors import InvalidInput, InvalidRange, SsiUnavailable
from vnstock_mcp.services.market_overview import (
    DEFAULT_INDICES,
    TOOL_DESCRIPTION,
    MarketOverviewService,
)
from vnstock_mcp.infra.ssi import VN_TZ, IndexDay, IndexFlows, IndexInfo

CATALOG = [
    IndexInfo("VNINDEX", "VNINDEX", "HOSE"),
    IndexInfo("VN30", "VN30", "HOSE"),
    IndexInfo("HNXINDEX", "HNXINDEX", "HNX"),
    IndexInfo("UPCOMINDEX", "UPCOMINDEX", "UPCOM"),
    IndexInfo("VNMIDCAP", "VNMIDCAP", "HOSE"),
    IndexInfo("VNSMALLCAP", "VNSMALLCAP", "HOSE"),
    IndexInfo("VNALLSHARE", "VNALLSHARE", "HOSE"),
]


def at(day: str, hhmm: str = "10:00") -> datetime:
    return datetime.fromisoformat(f"{day}T{hhmm}:00").replace(tzinfo=VN_TZ)


class Fake:
    """Fetcher giả ghi lại lời gọi; `missing` là tập (code, ngày) không có dữ liệu, `failing` là mã chỉ số bị lỗi."""

    def __init__(self, missing=(), failing=()):
        self.summary_calls: list[tuple[str, date]] = []
        self.flows_calls: list[tuple[str, date]] = []
        self.list_calls = 0
        self.missing = set(missing)
        self.failing = set(failing)

    def summary(self, code, day):
        self.summary_calls.append((code, day))
        if code in self.failing:
            raise SsiUnavailable(f"SSI lỗi với {code}")
        if (code, day) in self.missing:
            return None
        return IndexDay(
            code, day, 1000.0 + day.day, 1.5, 0.15, 800_000_000, 16_000_000_000_000,
            *((300, 150, 50, 5, 2) if code == "VNINDEX" else (None,) * 5),
        )

    def flows(self, code, day):
        self.flows_calls.append((code, day))
        if code in self.failing:
            raise SsiUnavailable(f"SSI lỗi với {code}")
        if (code, day) in self.missing:
            return None
        return IndexFlows(code, day, 10, 4, 6, 123_000 if code == "UPCOMINDEX" else 99_000, 5_000, 3_000, 2_000)

    def list(self):
        self.list_calls += 1
        return list(CATALOG)


class Clock:
    def __init__(self):
        self.t = 0.0

    def __call__(self):
        return self.t


def make(settings, now, fake=None, clock=None, **kw):
    fake = fake or Fake()
    svc = MarketOverviewService(
        settings, fetch_summary=fake.summary, fetch_flows=fake.flows, fetch_list=fake.list,
        clock=clock or Clock(), now=lambda: now, **kw,
    )
    return svc, fake


async def test_default_is_four_main_indices_latest_session(settings):
    svc, _ = make(settings, at("2026-11-27", "10:00"))
    out = await svc.overview()
    assert [i.code for i in out.indices] == list(DEFAULT_INDICES) == ["VNINDEX", "VN30", "HNXINDEX", "UPCOMINDEX"]
    assert out.trading_date == date(2026, 11, 27) and out.trading_dates == [date(2026, 11, 27)]
    assert all(i.value_unit == "point" and len(i.days) == 1 for i in out.indices)
    assert out.session.phase == "continuous" and out.session.is_trading_day is True
    assert out.source == "ssi"


async def test_default_date_before_open_and_on_weekend_uses_previous_session(settings):
    svc, _ = make(settings, at("2026-11-27", "08:30"))
    assert (await svc.overview(["VNINDEX"])).trading_date == date(2026, 11, 26)
    svc, _ = make(settings, at("2026-11-28", "11:00"))  # thứ Bảy
    out = await svc.overview(["VNINDEX"])
    assert out.trading_date == date(2026, 11, 27)
    assert out.session.is_trading_day is False and out.session.phase == "non_trading_day"


async def test_days_skip_weekends_and_holidays(settings):
    svc, fake = make(settings, at("2026-11-30", "16:00"))  # thứ Hai; 24/11 là ngày nghỉ (Ngày Văn hóa)
    out = await svc.overview(["VNINDEX"], days=5)
    expected = [date(2026, 11, d) for d in (23, 25, 26, 27, 30)]
    assert out.trading_dates == expected
    assert [d.trading_date for d in out.indices[0].days] == expected
    assert sorted(day for _, day in fake.summary_calls) == expected


async def test_extra_holiday_from_settings_is_skipped(settings):
    settings.market_extra_holidays = [date(2026, 11, 26)]
    svc, _ = make(settings, at("2026-11-27", "16:00"))
    out = await svc.overview(["VNINDEX"], days=2)
    assert out.trading_dates == [date(2026, 11, 25), date(2026, 11, 27)]


async def test_explicit_trading_date(settings):
    svc, _ = make(settings, at("2026-11-30", "16:00"))
    out = await svc.overview(["VN30"], trading_date=date(2026, 11, 26), days=2)
    assert out.trading_dates == [date(2026, 11, 25), date(2026, 11, 26)]
    out = await svc.overview(["VN30"], trading_date="2026-11-27")
    assert out.trading_date == date(2026, 11, 27)


async def test_invalid_trading_dates(settings):
    svc, _ = make(settings, at("2026-11-27", "10:00"))
    with pytest.raises(InvalidRange):
        await svc.overview(trading_date=date(2026, 11, 30))
    with pytest.raises(InvalidInput):
        await svc.overview(trading_date="27/11/2026")
    later, _ = make(settings, at("2026-11-29", "10:00"))
    with pytest.raises(InvalidInput) as weekend:
        await later.overview(trading_date=date(2026, 11, 28))
    assert weekend.value.details["previous_trading_day"] == "2026-11-27"
    with pytest.raises(InvalidInput):
        await later.overview(trading_date=date(2026, 11, 24))  # ngày lễ
    pre_open, _ = make(settings, at("2026-11-27", "08:00"))
    with pytest.raises(InvalidRange):
        await pre_open.overview(trading_date=date(2026, 11, 27))  # phiên chưa bắt đầu


@pytest.mark.parametrize("days", [0, -1, 11, True, 1.5, "3"])
async def test_days_bounds(settings, days):
    svc, fake = make(settings, at("2026-11-27", "10:00"))
    with pytest.raises(InvalidInput):
        await svc.overview(days=days)
    assert fake.summary_calls == []


async def test_days_bounds_accepted(settings):
    svc, _ = make(settings, at("2026-11-27", "16:00"))
    assert len((await svc.overview(["VNINDEX"], days=1)).indices[0].days) == 1
    assert len((await svc.overview(["VNINDEX"], days=10)).indices[0].days) == 10


async def test_invalid_index_code_lists_available(settings):
    svc, fake = make(settings, at("2026-11-27", "10:00"))
    with pytest.raises(InvalidInput) as e:
        await svc.overview(["VNINDEX", "NOPE"])
    assert e.value.code == "INVALID_INPUT"
    assert e.value.details["available"] == sorted(i.code for i in CATALOG)
    assert e.value.details["unknown"] == ["NOPE"]
    assert fake.summary_calls == []


async def test_max_indices_and_normalisation(settings):
    svc, _ = make(settings, at("2026-11-27", "10:00"))
    six = ["VNINDEX", "VN30", "HNXINDEX", "UPCOMINDEX", "VNMIDCAP", "VNSMALLCAP"]
    assert len((await svc.overview(six)).indices) == 6
    with pytest.raises(InvalidInput) as e:
        await svc.overview([*six, "VNALLSHARE"])
    assert e.value.details["max_indices"] == 6
    # chuẩn hóa hoa thường, khoảng trắng; trùng được gộp (nên 7 phần tử với 1 trùng vẫn hợp lệ)
    out = await svc.overview([" vnindex ", "VNINDEX", "vn30", *six[2:]])
    assert [i.code for i in out.indices] == ["VNINDEX", "VN30", "HNXINDEX", "UPCOMINDEX", "VNMIDCAP", "VNSMALLCAP"]
    with pytest.raises(InvalidInput):
        await svc.overview(["VNINDEX", "   "])


async def test_data_state_in_session_vs_after_close(settings):
    live, _ = make(settings, at("2026-11-27", "14:59"))
    out = await live.overview(["VNINDEX"], days=2)
    assert [d.data_state for d in out.indices[0].days] == ["final", "in_progress"]
    assert out.data_as_of is not None and out.data_as_of.date() == date(2026, 11, 27)
    closed, _ = make(settings, at("2026-11-27", "15:00"))
    out = await closed.overview(["VNINDEX"], days=2)
    assert [d.data_state for d in out.indices[0].days] == ["final", "final"]
    assert out.data_as_of == at("2026-11-27", "15:00")


async def test_upcom_foreign_and_proprietary_come_from_flows(settings):
    fake = Fake()
    svc, _ = make(settings, at("2026-11-27", "16:00"), fake)
    out = await svc.overview(["UPCOMINDEX", "VNINDEX"])
    upcom, vni = (i.days[0] for i in out.indices)
    assert ("UPCOMINDEX", date(2026, 11, 27)) in fake.flows_calls
    assert upcom.foreign_net_value_vnd == 123_000 and vni.foreign_net_value_vnd == 99_000
    assert upcom.proprietary_net_value_vnd == 2_000 and upcom.foreign_net_volume == 6
    assert upcom.foreign_buy_volume == 10 and upcom.foreign_sell_volume == 4
    assert upcom.value == 1027.0 and upcom.total_value_vnd == 16_000_000_000_000


async def test_foreign_buy_sell_values_are_always_null_and_breadth_null_outside_vnindex(settings):
    svc, _ = make(settings, at("2026-11-27", "16:00"))
    out = await svc.overview()
    for idx in out.indices:
        d = idx.days[0]
        assert d.foreign_buy_value_vnd is None and d.foreign_sell_value_vnd is None
        dumped = d.model_dump()
        assert dumped["foreign_buy_value_vnd"] is None and "foreign_net_value_vnd" in dumped
    by = {i.code: i.days[0] for i in out.indices}
    assert (by["VNINDEX"].advances, by["VNINDEX"].declines, by["VNINDEX"].ceiling_count) == (300, 150, 5)
    assert by["HNXINDEX"].advances is None and by["UPCOMINDEX"].floor_count is None


async def test_one_index_failing_does_not_fail_the_others(settings):
    svc, _ = make(settings, at("2026-11-27", "16:00"), Fake(failing={"VN30"}))
    out = await svc.overview(days=2)
    by = {i.code: i for i in out.indices}
    assert by["VN30"].days == [] and by["VN30"].error.code == "SSI_UNAVAILABLE" and "VN30" in by["VN30"].error.message
    assert len(by["VNINDEX"].days) == 2 and by["VNINDEX"].error is None


async def test_all_indices_failing_raises_ssi_unavailable(settings):
    svc, _ = make(settings, at("2026-11-27", "16:00"), Fake(failing={"VNINDEX", "VN30"}))
    with pytest.raises(SsiUnavailable) as e:
        await svc.overview(["VNINDEX", "VN30"])
    assert set(e.value.details["errors"]) == {"VNINDEX", "VN30"}


async def test_missing_days_are_omitted_and_listed(settings):
    gap = date(2026, 11, 26)
    svc, _ = make(settings, at("2026-11-27", "16:00"), Fake(missing={("VNINDEX", gap)}))
    out = await svc.overview(["VNINDEX", "VN30"], days=3)
    vni, vn30 = out.indices
    assert [d.trading_date for d in vni.days] == [date(2026, 11, 25), date(2026, 11, 27)]
    assert vni.missing_dates == [gap] and vn30.missing_dates == []


async def test_all_days_missing_gives_null_as_of(settings):
    fake = Fake(missing={("VNINDEX", date(2026, 11, 27))})
    svc, _ = make(settings, at("2026-11-27", "16:00"), fake)
    out = await svc.overview(["VNINDEX"])
    assert out.indices[0].days == [] and out.indices[0].missing_dates == [date(2026, 11, 27)]
    assert out.data_as_of is None


async def test_final_days_cached_24h_live_day_cached_60s(settings):
    clock, fake = Clock(), Fake()
    svc, _ = make(settings, at("2026-11-27", "10:00"), fake, clock)
    await svc.overview(["VNINDEX"], days=2)  # 26/11 final, 27/11 đang chạy
    assert len(fake.summary_calls) == 2
    clock.t = 59
    await svc.overview(["VNINDEX"], days=2)
    assert len(fake.summary_calls) == 2  # còn trong 60 giây
    clock.t = 61
    await svc.overview(["VNINDEX"], days=2)
    assert sorted(d for _, d in fake.summary_calls[2:]) == [date(2026, 11, 27)]  # chỉ ngày đang chạy lấy lại
    assert len(fake.flows_calls) == 3
    clock.t = 24 * 3600 + 1
    await svc.overview(["VNINDEX"], days=2)
    assert date(2026, 11, 26) in [d for _, d in fake.summary_calls[3:]]  # ngày final hết hạn sau 24 giờ


async def test_session_day_cached_briefly_even_after_close(settings):
    # sau 15:00 ngày hôm nay đã final nhưng số cuối ngày (tự doanh) có thể về muộn, nên không giữ 24 giờ
    clock, fake = Clock(), Fake()
    svc, _ = make(settings, at("2026-11-27", "16:00"), fake, clock)
    await svc.overview(["VNINDEX"])
    clock.t = 61
    await svc.overview(["VNINDEX"])
    assert len(fake.summary_calls) == 2


async def test_custom_ttls_and_index_list_cached_24h(settings):
    clock, fake = Clock(), Fake()
    svc, _ = make(settings, at("2026-11-30", "16:00"), fake, clock, ttl_final=1000, ttl_live=5)
    await svc.overview(["VNINDEX"], trading_date=date(2026, 11, 26))
    clock.t = 999
    await svc.overview(["VN30"], trading_date=date(2026, 11, 26))
    await svc.overview(["VNINDEX"], trading_date=date(2026, 11, 26))
    assert fake.list_calls == 1 and len(fake.summary_calls) == 2
    clock.t = 24 * 3600 + 1
    await svc.overview(["VNINDEX"], trading_date=date(2026, 11, 26))
    assert fake.list_calls == 2


async def test_errors_are_not_cached(settings):
    fake = Fake(failing={"VNINDEX"})
    svc, _ = make(settings, at("2026-11-27", "16:00"), fake)
    with pytest.raises(SsiUnavailable):
        await svc.overview(["VNINDEX"])
    fake.failing.clear()
    out = await svc.overview(["VNINDEX"])
    assert out.indices[0].error is None and len(out.indices[0].days) == 1


async def test_output_is_json_serialisable(settings):
    svc, _ = make(settings, at("2026-11-27", "16:00"))
    out = await svc.overview(days=2)
    dumped = out.model_dump(mode="json")
    assert dumped["indices"][0]["days"][0]["trading_date"] == "2026-11-26"
    assert dumped["fetched_at"] and dumped["session"] == {"phase": "closed", "is_trading_day": True}


def test_tool_description_documents_limits():
    for needle in ("VNINDEX", "foreign_buy_value_vnd", "HNXINDEX", "tự doanh", "missing_dates", "1-10", "6 mã"):
        assert needle in TOOL_DESCRIPTION
