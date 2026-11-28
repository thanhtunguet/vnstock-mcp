import asyncio
import json
from datetime import date, datetime, timedelta
from pathlib import Path

import pytest

from vnstock_mcp.services.corporate_actions import (
    TOOL_DESCRIPTION,
    CorporateActionService,
    split_segments,
)
from vnstock_mcp.core.errors import InvalidInput, InvalidRange, RangeTooLarge, SsiUnavailable, UnknownSymbol
from vnstock_mcp.services.prices import Security
from vnstock_mcp.infra.ssi import VN_TZ, CorporateAction, parse_corporate_actions

NOW = datetime(2026, 11, 27, 10, 0, tzinfo=VN_TZ)
FIXTURE = Path(__file__).parent / "fixtures" / "ssi" / "corporate_actions.json"


class StubPrices:
    def __init__(self, known=("AAA", "FPT")):
        self.known = known
        self.calls = []

    async def resolve(self, symbol, exchange=None):
        self.calls.append((symbol, exchange))
        sym = symbol.strip().upper()
        if sym not in self.known:
            raise UnknownSymbol(f"Không tìm thấy mã '{sym}'")
        return Security(exchange or "HOSE", sym, sym, sym, "stock")


def act(symbol="AAA", event_type="cash_dividend", title=None, ex=None, record=None, issue=None, exchange="HOSE", ratio=None, cash=None):
    return CorporateAction(symbol, exchange, event_type, title or f"{symbol} - {event_type}", ex, record, issue, ratio, cash)


class Fake:
    """Fetcher giả: trả các sự kiện có ngày lọc (ex_date, hoặc issue_date nếu thiếu) nằm trong đoạn, giống SSI."""

    def __init__(self, rows):
        self.rows = rows
        self.calls = []

    def __call__(self, symbol, start, end):
        self.calls.append((symbol, start, end))
        out = []
        for a in self.rows:
            d = a.ex_date or a.issue_date
            if d and start <= d <= end and (symbol is None or a.symbol == symbol):
                out.append(a)
        return out


def make(settings, rows=(), prices=None, now=NOW, clock=None, **kw):
    fake = rows if callable(rows) else Fake(list(rows))
    extra = {"clock": clock} if clock else {}
    svc = CorporateActionService(prices or StubPrices(), settings, fetch=fake, now=lambda: now, **extra, **kw)
    return svc, fake


def test_split_segments_covers_range_without_overlap():
    segs = split_segments(date(2026, 11, 1), date(2026, 11, 12))
    assert segs == [(date(2026, 11, 1), date(2026, 11, 5)), (date(2026, 11, 6), date(2026, 11, 10)), (date(2026, 11, 11), date(2026, 11, 12))]
    assert split_segments(date(2026, 11, 1), date(2026, 11, 1)) == [(date(2026, 11, 1), date(2026, 11, 1))]
    assert len(split_segments(date(2026, 1, 1), date(2026, 1, 1) + timedelta(days=119))) == 24


async def test_splits_into_segments_and_merges(settings):
    rows = [
        act(ex=date(2026, 11, 2), issue=date(2026, 11, 20)),
        act(event_type="bonus_shares", ex=date(2026, 11, 8), issue=date(2026, 11, 9)),
        act(event_type="stock_dividend", ex=date(2026, 11, 12), issue=date(2026, 12, 1)),
    ]
    svc, fake = make(settings, rows)
    out = await svc.get("aaa", start_date=date(2026, 11, 1), end_date=date(2026, 11, 12))
    assert sorted(fake.calls) == [
        ("AAA", date(2026, 11, 1), date(2026, 11, 5)),
        ("AAA", date(2026, 11, 6), date(2026, 11, 10)),
        ("AAA", date(2026, 11, 11), date(2026, 11, 12)),
    ]
    assert [i.ex_date for i in out.items] == ["2026-11-02", "2026-11-08", "2026-11-12"]
    assert (out.range_start, out.range_end, out.source) == ("2026-11-01", "2026-11-12", "ssi")
    assert out.fetched_at == NOW


async def test_dedup_by_symbol_type_exdate_title(settings):
    dup = act(ex=date(2026, 11, 3), issue=date(2026, 11, 20), title="AAA - Trả cổ tức")
    other_title = act(ex=date(2026, 11, 3), issue=date(2026, 11, 20), title="AAA - Trả cổ tức đợt 2")

    def fetch(symbol, start, end):
        return [dup, dup, other_title] if start <= date(2026, 11, 3) <= end else []

    svc, _ = make(settings, fetch)
    out = await svc.get("AAA", start_date=date(2026, 11, 1), end_date=date(2026, 11, 10))
    assert [i.title for i in out.items] == ["AAA - Trả cổ tức", "AAA - Trả cổ tức đợt 2"]


async def test_range_limits_with_symbol(settings):
    svc, _ = make(settings)
    start = date(2026, 11, 1)
    await svc.get("AAA", start_date=start, end_date=start + timedelta(days=119))  # 120 ngày: được
    with pytest.raises(RangeTooLarge) as e:
        await svc.get("AAA", start_date=start, end_date=start + timedelta(days=120))
    assert e.value.code == "RANGE_TOO_LARGE" and e.value.details["max_days"] == 120


async def test_range_limits_without_symbol(settings):
    svc, fake = make(settings)
    start = date(2026, 11, 1)
    await svc.get(start_date=start, end_date=start + timedelta(days=13))
    assert {c[0] for c in fake.calls} == {None}
    with pytest.raises(RangeTooLarge) as e:
        await svc.get(start_date=start, end_date=start + timedelta(days=14))
    assert e.value.details["max_days"] == 14


async def test_invalid_range(settings):
    svc, fake = make(settings)
    with pytest.raises(InvalidRange):
        await svc.get("AAA", start_date=date(2026, 11, 5), end_date=date(2026, 11, 4))
    assert fake.calls == []


async def test_default_ranges(settings):
    svc, _ = make(settings)
    out = await svc.get("AAA")
    assert (out.range_start, out.range_end) == ("2026-11-13", "2026-12-27")  # -14 / +30 ngày
    out = await svc.get()  # cả thị trường: mặc định phải nằm trong giới hạn 14 ngày
    assert (date.fromisoformat(out.range_end) - date.fromisoformat(out.range_start)).days + 1 <= 14
    out = await svc.get("AAA", start_date=date(2026, 11, 1))  # chỉ có start
    assert (out.range_start, out.range_end) == ("2026-11-01", "2026-12-15")  # end = start + 44 ngày (cùng độ dài cửa sổ mặc định)
    out = await svc.get("AAA", end_date=date(2026, 12, 31))  # chỉ có end
    assert (out.range_start, out.range_end) == ("2026-11-17", "2026-12-31")


async def test_event_type_filter(settings):
    rows = [
        act(ex=date(2026, 11, 2)),
        act(event_type="rights_issue", ex=date(2026, 11, 3)),
        act(event_type="other", issue=date(2026, 11, 4)),
    ]
    svc, _ = make(settings, rows)
    kw = dict(start_date=date(2026, 11, 1), end_date=date(2026, 11, 5))
    out = await svc.get("AAA", event_types=["rights_issue", "other"], **kw)
    assert [i.event_type for i in out.items] == ["rights_issue", "other"]
    assert len((await svc.get("AAA", event_types=[], **kw)).items) == 3
    with pytest.raises(InvalidInput) as e:
        await svc.get("AAA", event_types=["cash_dividend", "bogus"], **kw)
    assert e.value.details["invalid"] == ["bogus"] and "other" in e.value.details["allowed"]


async def test_sort_with_null_ex_date_last(settings):
    rows = [
        act(symbol="ZZZ", event_type="other", issue=date(2026, 11, 2), title="ZZZ - b"),
        act(symbol="AAA", event_type="other", issue=date(2026, 11, 2), title="AAA - b"),
        act(symbol="AAA", ex=date(2026, 11, 4), issue=date(2026, 12, 1)),
        act(symbol="AAA", event_type="bonus_shares", ex=date(2026, 11, 3), issue=date(2026, 11, 30)),
    ]
    svc, _ = make(settings, rows)
    out = await svc.get(start_date=date(2026, 11, 1), end_date=date(2026, 11, 7))
    assert [(i.symbol, i.ex_date) for i in out.items] == [("AAA", "2026-11-03"), ("AAA", "2026-11-04"), ("AAA", None), ("ZZZ", None)]


async def test_exchange_filter_without_symbol(settings):
    rows = [
        act(symbol="AAA", exchange="HOSE", ex=date(2026, 11, 2)),
        act(symbol="CCC", exchange="HNX", ex=date(2026, 11, 2)),
        act(symbol="DDD", exchange=None, ex=date(2026, 11, 2)),
    ]
    prices = StubPrices()
    svc, fake = make(settings, rows, prices=prices)
    kw = dict(start_date=date(2026, 11, 1), end_date=date(2026, 11, 5))
    assert [i.symbol for i in (await svc.get(exchange="hnx", **kw)).items] == ["CCC"]
    assert prices.calls == []  # không resolve khi không có symbol
    assert len((await svc.get(**kw)).items) == 3
    assert len(fake.calls) == 1  # lần hai lấy từ cache dù khác bộ lọc sàn
    with pytest.raises(InvalidInput):
        await svc.get(exchange="NYSE", **kw)


async def test_symbol_is_resolved_and_unknown_propagates(settings):
    prices = StubPrices()
    svc, fake = make(settings, [act(symbol="FPT", ex=date(2026, 11, 2)), act(symbol="AAA", ex=date(2026, 11, 2))], prices=prices)
    out = await svc.get(" fpt ", exchange="HOSE", start_date=date(2026, 11, 1), end_date=date(2026, 11, 5))
    assert prices.calls == [(" fpt ", "HOSE")]
    assert [i.symbol for i in out.items] == ["FPT"]
    assert fake.calls[0][0] == "FPT"
    with pytest.raises(UnknownSymbol):
        await svc.get("NOPE", start_date=date(2026, 11, 1), end_date=date(2026, 11, 5))
    assert len(fake.calls) == 1  # không gọi SSI khi mã không tồn tại


async def test_ttl_selection_past_vs_live(settings):
    t = [0.0]
    rows = [act(ex=date(2026, 11, 2)), act(ex=date(2026, 11, 28))]
    svc, fake = make(settings, rows, clock=lambda: t[0], ttl_past=6 * 3600, ttl_live=30 * 60)
    # đoạn 1 hoàn toàn trong quá khứ (hết 11-26), đoạn 2 chứa hôm nay (11-27)
    kw = dict(start_date=date(2026, 11, 22), end_date=date(2026, 12, 1))
    await svc.get("AAA", **kw)
    assert len(fake.calls) == 2
    t[0] = 29 * 60
    await svc.get("AAA", **kw)
    assert len(fake.calls) == 2  # cả hai còn hạn
    t[0] = 31 * 60
    await svc.get("AAA", **kw)
    assert [c[1] for c in fake.calls[2:]] == [date(2026, 11, 27)]  # chỉ đoạn có hôm nay bị gọi lại
    t[0] = 6 * 3600 + 1
    await svc.get("AAA", **kw)
    assert len(fake.calls) == 5  # sau 6 giờ đoạn quá khứ cũng làm mới


async def test_future_segment_uses_live_ttl(settings):
    t = [0.0]
    svc, fake = make(settings, [], clock=lambda: t[0])
    kw = dict(start_date=date(2026, 12, 10), end_date=date(2026, 12, 12))
    await svc.get("AAA", **kw)
    t[0] = 31 * 60
    await svc.get("AAA", **kw)
    assert len(fake.calls) == 2


async def test_ssi_error_is_not_cached(settings):
    state = {"n": 0}

    def fetch(symbol, start, end):
        state["n"] += 1
        if state["n"] == 1:
            raise SsiUnavailable("SSI lỗi")
        return []

    svc, _ = make(settings, fetch)
    kw = dict(start_date=date(2026, 11, 1), end_date=date(2026, 11, 3))
    with pytest.raises(SsiUnavailable):
        await svc.get("AAA", **kw)
    assert (await svc.get("AAA", **kw)).items == []


async def test_concurrent_identical_requests_share_one_fetch(settings):
    calls = []

    def fetch(symbol, start, end):
        calls.append(start)
        return []

    svc, _ = make(settings, fetch)
    kw = dict(start_date=date(2026, 11, 1), end_date=date(2026, 11, 3))
    await asyncio.gather(svc.get("AAA", **kw), svc.get("AAA", **kw))
    assert len(calls) == 1


async def test_concurrency_bounded_by_semaphore(settings):
    import threading

    lock = threading.Lock()
    state = {"cur": 0, "max": 0}

    def fetch(symbol, start, end):
        import time

        with lock:
            state["cur"] += 1
            state["max"] = max(state["max"], state["cur"])
        time.sleep(0.02)
        with lock:
            state["cur"] -= 1
        return []

    svc, _ = make(settings, fetch)
    await svc.get("AAA", start_date=date(2026, 11, 1), end_date=date(2026, 11, 30))  # 6 đoạn
    assert state["max"] == 1  # SSI trả 429 khi gọi song song corporateActions


async def test_output_mapping_from_fixture(settings):
    rows = parse_corporate_actions(json.loads(FIXTURE.read_text())["data"])
    svc, _ = make(settings, rows)
    out = await svc.get(start_date=date(2026, 11, 25), end_date=date(2026, 11, 27))
    by_sym = {i.symbol: i for i in out.items}
    assert set(by_sym) == {"AAA", "BBB", "CCC", "DDD", "EEE", "FFF"}  # AAA niêm yết bổ sung (10-29) nằm ngoài khoảng
    aaa = by_sym["AAA"]
    assert (aaa.event_type, aaa.ex_date, aaa.record_date, aaa.payment_date, aaa.announcement_date) == (
        "cash_dividend", "2026-11-27", "2026-11-30", "2026-12-10", None)
    assert (aaa.ratio, aaa.cash_per_share_vnd, aaa.affects_price_history) == ("0.9775", 1000, True)
    assert aaa.exercise_price is None and aaa.description is None
    assert by_sym["CCC"].event_type == "rights_issue" and by_sym["CCC"].cash_per_share_vnd is None
    ddd = by_sym["DDD"]
    assert (ddd.event_type, ddd.ex_date, ddd.payment_date, ddd.announcement_date, ddd.affects_price_history) == (
        "shareholder_meeting", None, None, "2026-11-27", False)
    assert by_sym["FFF"].event_type == "other" and not by_sym["FFF"].affects_price_history
    assert [i.ex_date for i in out.items][-2:] == [None, None]
    for i in out.items:
        assert i.affects_price_history == (i.event_type in {"cash_dividend", "stock_dividend", "bonus_shares", "rights_issue"})
        assert i.exercise_price is None and i.description is None


def test_tool_description_documents_key_points():
    for needle in ("ex_date", "adjustment_status", "adjusted", "unadjusted", "120 ngày", "14 ngày", "RANGE_TOO_LARGE", "cash_dividend", "announcement_date"):
        assert needle in TOOL_DESCRIPTION
