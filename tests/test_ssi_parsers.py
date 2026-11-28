"""Parser SSI chạy trên fixture trong tests/fixtures/ssi (giữ tên trường thật, số giả)."""

import json
import sys
import types
from datetime import date
from pathlib import Path

import pytest

from vnstock_mcp.infra import ssi

FIX = Path(__file__).parent / "fixtures" / "ssi"


def body(name):
    return json.loads((FIX / f"{name}.json").read_text(encoding="utf-8"))


def rows(name):
    return ssi.rows_from_bodies([body(name)])


def test_rows_from_bodies_merges_pages_and_skips_no_content():
    page = {"code": 200, "data": [{"a": 1}]}
    assert ssi.rows_from_bodies([page, {"code": 204, "msg": "No Content"}, [{"a": 2}], page]) == [{"a": 1}, {"a": 2}, {"a": 1}]
    assert ssi.rows_from_bodies([]) == []


@pytest.mark.parametrize("bad", ["text", {"code": 200}, {"data": "x"}, [1, 2]])
def test_rows_from_bodies_rejects_unknown_shapes(bad):
    with pytest.raises(ValueError):
        ssi.rows_from_bodies([bad])


def test_daily_summary_converts_units_and_sorts():
    out = ssi.parse_daily_summary(list(reversed(rows("summary"))))
    assert [s.trading_date for s in out] == [date(2026, 11, 26), date(2026, 11, 27)]
    last = out[-1]
    assert last.close == 10.5 and last.open == 10.1  # VND → nghìn VND
    assert last.price_change == 0.3
    assert last.matched_volume == 1_000_000 and last.matched_value_vnd == 10_300_500_000  # VND nguyên
    assert last.foreign_buy_value_vnd == 2_060_000_000 and last.foreign_room_remaining == 30_000_000
    assert isinstance(last.matched_volume, int)


def test_daily_summary_missing_fields_are_none():
    (s,) = ssi.parse_daily_summary(rows("summary_sparse"))
    assert s.close == 5.0 and s.matched_volume == 0
    assert s.open is None and s.high is None and s.foreign_buy_volume is None and s.put_through_volume is None


def test_daily_summary_requires_symbol_and_date():
    with pytest.raises(ValueError):
        ssi.parse_daily_summary([{"tradingDate": "2026/11/27"}])
    with pytest.raises(ValueError):
        ssi.parse_daily_summary([{"symbol": "AAA"}])
    with pytest.raises(ValueError):
        ssi.parse_daily_summary([{"symbol": "AAA", "tradingDate": "27-11-2026"}])
    with pytest.raises(ValueError):
        ssi.parse_daily_summary([{"symbol": "AAA", "tradingDate": "2026/11/27", "close": "abc"}])


def test_price_limits_skip_derivatives_and_convert_units():
    limits = ssi.parse_price_limits(rows("masterdata"))
    assert set(limits) == {"AAA", "BBB"}
    a = limits["AAA"]
    assert (a.reference, a.ceiling, a.floor, a.exchange) == (10.0, 10.7, 9.3, "HOSE")
    assert limits["BBB"].ceiling == 5.7505 and limits["BBB"].trading_date == date(2026, 11, 27)


def test_security_detail():
    d = ssi.parse_security_detail(rows("security"))
    assert d.symbol == "AAA" and d.exchange == "HOSE" and d.lot_size == 100
    assert d.listed_shares == 1_000_000_000 and d.icb_code == "9537" and d.icb_name == "Phần mềm"
    assert ssi.parse_security_detail([]) is None
    sparse = ssi.parse_security_detail([{"symbol": "ZZZ", "listedShare": "0", "icbCode": "", "icbName": None}])
    assert sparse.listed_shares is None and sparse.icb_code is None and sparse.icb_name is None


def test_corporate_actions_classification_and_amounts():
    out = {a.symbol + a.event_type: a for a in ssi.parse_corporate_actions(rows("corporate_actions"))}
    div = out["AAAcash_dividend"]
    assert div.cash_per_share_vnd == 1000 and div.ex_date == date(2026, 11, 27)
    assert div.record_date == date(2026, 11, 30) and div.issue_date == date(2026, 12, 10) and div.ratio == "0.9775"
    assert out["BBBbonus_shares"].cash_per_share_vnd is None
    assert out["CCCrights_issue"].ratio == "10:1"
    assert out["DDDshareholder_meeting"].ex_date is None and out["DDDshareholder_meeting"].ratio is None
    assert out["AAAadditional_listing"].ex_date is None
    assert out["EEEstock_dividend"].cash_per_share_vnd is None
    assert out["FFFother"].event_type == "other"


@pytest.mark.parametrize(
    "title,expected",
    [
        ("X - Trả cổ tức Đợt 1 năm 2026 bằng tiền 1.000 đồng/cổ phiếu", "cash_dividend"),
        ("X - Phát hành cổ phiếu trả cổ tức tỷ lệ 10%", "stock_dividend"),
        ("X - Phát hành cổ phiếu thưởng tỷ lệ 45%", "bonus_shares"),
        ("X - Tổ chức ĐHĐCĐ bất thường 2027", "shareholder_meeting"),
        ("X - Lấy ý kiến cổ đông bằng văn bản", "shareholder_meeting"),
        ("X - Chính thức niêm yết trên HOSE", "additional_listing"),
        ("X - BCTC Riêng lẻ Quý 3/2026", "other"),
        ("X - Hủy đăng ký giao dịch cổ phiếu trên sàn UPCOM", "other"),
    ],
)
def test_classify_event(title, expected):
    assert ssi.classify_event(title) == expected


def test_cash_amount_handles_thousand_separators():
    (a,) = ssi.parse_corporate_actions([{"symbol": "X", "eventTitle": "X - Trả cổ tức bằng tiền 1.500 đồng/cổ phiếu"}])
    assert a.cash_per_share_vnd == 1500


def test_corporate_action_requires_title():
    with pytest.raises(ValueError):
        ssi.parse_corporate_actions([{"symbol": "X"}])


def test_index_list_strips_and_dedupes():
    out = ssi.parse_index_list(rows("index_list"))
    codes = [i.code for i in out]
    assert codes == ["VN30", "VNINDEX", "HNXINDEX", "UPCOMINDEX", "VNDIVIDEND"]
    assert {i.code: i.board for i in out}["UPCOMINDEX"] == "UPCOM"


def test_index_summary_and_flows_for_main_index():
    day = date(2026, 11, 27)
    summ = ssi.parse_index_summary(body("index_summary"), "VNINDEX", day)
    assert summ.value == 1650.5 and summ.change == -5.5 and summ.advances == 40 and summ.ceiling_count == 7
    assert summ.total_value_vnd == 16_000_000_000_000
    flows = ssi.parse_index_flows(body("index_summary"), "VNINDEX", day)
    assert flows.foreign_net_value_vnd == -170_000_000_000 and flows.foreign_net_volume == 1_000_000
    assert flows.proprietary_net_value_vnd == -300_000_000_000


def test_index_without_breadth_or_flows_gives_none_not_zero():
    day = date(2026, 11, 27)
    summ = ssi.parse_index_summary(body("index_summary_upcom"), "UPCOMINDEX", day)
    assert summ.value == 118.24 and summ.advances is None and summ.floor_count is None
    flows = ssi.parse_index_flows(body("index_summary_upcom"), "UPCOMINDEX", day)
    assert flows.foreign_net_value_vnd is None and flows.proprietary_net_value_vnd is None


def test_index_day_not_present_returns_none():
    assert ssi.parse_index_summary(body("index_summary"), "VNINDEX", date(2026, 11, 26)) is None
    assert ssi.parse_index_flows([], "VNINDEX", date(2026, 11, 26)) is None


def test_fetch_wraps_source_errors(monkeypatch):
    class Env:
        http_status = 500
        body = None

    class Src:
        def summary(self, *a, **k):
            return [Env()]

    monkeypatch.setitem(sys.modules, "vnstock_oapi", types.SimpleNamespace(source=lambda name: Src()))
    with pytest.raises(ssi.SsiUnavailable):
        ssi.fetch_daily_summary("AAA", date(2026, 11, 20), date(2026, 11, 27))


def test_fetch_wraps_parse_errors(monkeypatch):
    class Env:
        http_status = 200
        body = {"code": 200, "data": [{"symbol": "AAA"}]}  # thiếu tradingDate

    class Src:
        def summary(self, *a, **k):
            return [Env()]

    monkeypatch.setitem(sys.modules, "vnstock_oapi", types.SimpleNamespace(source=lambda name: Src()))
    with pytest.raises(ssi.SsiUnavailable):
        ssi.fetch_daily_summary("AAA", date(2026, 11, 20), date(2026, 11, 27))


def test_adjustment_status_by_interval_and_asset():
    from collections import namedtuple
    from datetime import datetime

    Row = namedtuple("Row", "time open high low close volume")

    class Frame:  # thay DataFrame để unit test không cần pandas
        attrs = {"price_unit": "thousand_vnd"}

        def itertuples(self, index=False):
            return iter([Row(datetime(2026, 11, 27, 7, 0, tzinfo=ssi.VN_TZ), 1.0, 1.0, 1.0, 1.0, 1)])

    frame = Frame()
    status = lambda interval, asset: ssi._series_from_frame(frame, interval, asset).adjustment_status  # noqa: E731
    assert [status(i, "equity") for i in ("1D", "1W", "1M")] == ["adjusted"] * 3
    assert [status(i, "etf") for i in ("1D",)] == ["adjusted"]
    assert [status(i, "equity") for i in ("1m", "5m", "1H")] == ["unadjusted"] * 3
    assert status("1D", "index") == status("1D", "warrant") == "unknown"
