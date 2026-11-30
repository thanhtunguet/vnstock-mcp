"""Kiểm thử tích hợp trên PostgreSQL 18 thật có pg_textsearch và pg_trgm.

Chạy: TEST_DATABASE_URL=postgresql://admin:pw@host:port/postgres pytest tests/test_integration_db.py
Mỗi module tạo một database riêng rồi xóa đi.
"""

from __future__ import annotations

import asyncio
import contextlib
import os
import uuid
from datetime import date, datetime, timedelta, timezone

import psycopg
import pytest
from sqlalchemy.engine import make_url
from psycopg.rows import dict_row

from conftest import TEST_DB, make_result, requires_db
from vnstock_mcp.services.charts import ChartStore
from vnstock_mcp.core.config import Settings
from vnstock_mcp.infra.db import make_pool
from vnstock_mcp.core.errors import AmbiguousSymbol, SsiUnavailable, UnknownSymbol, UnsupportedInstrument
from vnstock_mcp.migrate import upgrade_to_head
from vnstock_mcp.services.prices import PriceService
from vnstock_mcp.services.search import SearchService
from vnstock_mcp.infra.ssi import SecurityRow
from vnstock_mcp.services.sync import SyncService

pytestmark = requires_db


def R(ex, sym, vi, en="", typ="stock"):
    return SecurityRow(ex, sym, vi, en, typ)


CATALOG = {
    "HOSE": [
        R("HOSE", "FPT", "Công ty Cổ phần FPT", "FPT Corporation"),
        R("HOSE", "FPTS", "Công ty Cổ phần Chứng khoán FPT", "FPT Securities"),
        R("HOSE", "VCB", "Ngân hàng TMCP Ngoại thương Việt Nam", "Joint Stock Commercial Bank for Foreign Trade of Vietnam"),
        R("HOSE", "CTG", "Ngân hàng TMCP Công thương Việt Nam", "Vietnam Joint Stock Commercial Bank for Industry and Trade"),
        R("HOSE", "BID", "Ngân hàng TMCP Đầu tư và Phát triển Việt Nam", "Bank for Investment and Development of Vietnam"),
        R("HOSE", "VNM", "Công ty Cổ phần Sữa Việt Nam", "Vietnam Dairy Products"),
        R("HOSE", "HPG", "Công ty Cổ phần Tập đoàn Hòa Phát", "Hoa Phat Group"),
        R("HOSE", "E1VFVN30", "Quỹ ETF VFMVN30", "VFMVN30 ETF", "etf"),
        R("HOSE", "CFPT2301", "Chứng quyền FPT/SSI/KIS", "", "covered_warrant"),
        R("HOSE", "VN30", "", "", "index"),
        R("HOSE", "FUCTVGF4", "Quỹ đầu tư", "", "fund"),
        R("HOSE", "SSI", "Công ty Cổ phần Chứng khoán SSI", "SSI Securities"),
        R("HOSE", "ACB", "Ngân hàng TMCP Á Châu", "Asia Commercial Bank"),
    ],
    "HNX": [
        R("HNX", "SHS", "Công ty Cổ phần Chứng khoán Sài Gòn - Hà Nội", "Saigon-Hanoi Securities"),
        R("HNX", "PVS", "Tổng Công ty Cổ phần Dịch vụ Kỹ thuật Dầu khí Việt Nam", "PetroVietnam Technical Services"),
        R("HNX", "ACB", "Ngân hàng TMCP Á Châu (HNX)", "Asia Commercial Bank HNX"),  # trùng mã với HOSE
        R("HNX", "BAB126030", "Trái phiếu", "", "bond"),
    ],
    "UPCOM": [
        R("UPCOM", "BSR", "Công ty Cổ phần Lọc hóa dầu Bình Sơn", "Binh Son Refining"),
        R("UPCOM", "QNS", "Công ty Cổ phần Đường Quảng Ngãi", "Quang Ngai Sugar"),
    ],
}


def filler(n: int) -> dict:
    return {"HOSE": [R("HOSE", f"X{i:03d}", f"Công ty Cổ phần Sản xuất Thương mại {i}", f"Trading Manufacturing Company {i}") for i in range(n)]}


def with_filler(n: int) -> dict:
    """CATALOG cộng thêm n mã HOSE (không ghi đè danh sách HOSE gốc)."""
    return {**CATALOG, "HOSE": CATALOG["HOSE"] + filler(n)["HOSE"]}


def fetch_from(catalog):
    return lambda: {ex: list(rows) for ex, rows in catalog.items()}


def admin_conninfo() -> str:
    return TEST_DB


@pytest.fixture(scope="module")
def test_db_url():
    name = f"vnstock_test_{uuid.uuid4().hex[:8]}"
    with psycopg.connect(admin_conninfo(), autocommit=True) as admin:
        admin.execute(f'CREATE DATABASE "{name}"')
    url = make_url(admin_conninfo()).set(database=name).render_as_string(hide_password=False)
    os.environ.pop("APP_DB_ROLE", None)
    upgrade_to_head(url)
    yield url
    with psycopg.connect(admin_conninfo(), autocommit=True) as admin:
        admin.execute(f'DROP DATABASE "{name}" WITH (FORCE)')


@pytest.fixture
async def pool(test_db_url):
    with psycopg.connect(test_db_url, autocommit=True) as c:
        c.execute("TRUNCATE securities, sync_runs, charts")
    p = make_pool(test_db_url, max_size=8)
    await p.open(wait=True, timeout=20)
    yield p
    await p.close()


@pytest.fixture
def cfg(tmp_path, test_db_url) -> Settings:
    return Settings(database_url=test_db_url, charts_dir=tmp_path / "charts", public_base_url="https://stock.example.com", sync_min_symbols_per_exchange=1, _env_file=None)


async def synced(pool, cfg, catalog=CATALOG):
    result = await SyncService(pool, cfg, fetch_from(catalog)).run()
    assert result.status == "success", result
    return result


async def q(pool, cfg, query, **kw):
    hits, _ = await SearchService(pool, cfg).search(query, **kw)
    return [(h.symbol, h.exchange) for h in hits], hits


# ---------------------------------------------------------------- đồng bộ


async def test_sync_populates_and_is_idempotent(pool, cfg):
    first = await synced(pool, cfg)
    assert first.counts == {"HOSE": 13, "HNX": 4, "UPCOM": 2}
    async with pool.connection() as c:
        before = (await (await c.execute("SELECT count(*) n, min(last_seen_at) t FROM securities")).fetchone())
    await asyncio.sleep(0.05)
    second = await synced(pool, cfg)
    assert second.deactivated == 0
    async with pool.connection() as c:
        after = (await (await c.execute("SELECT count(*) n, min(last_seen_at) t, count(*) FILTER (WHERE is_active) a FROM securities")).fetchone())
        runs = (await (await c.execute("SELECT count(*) n FROM sync_runs WHERE status='success'")).fetchone())["n"]
    assert after["n"] == before["n"] == 19 and after["a"] == 19 and after["t"] > before["t"] and runs == 2


async def test_failed_board_keeps_previous_snapshot(pool, cfg):
    await synced(pool, cfg)

    def boom():
        raise SsiUnavailable("HNX down")

    result = await SyncService(pool, cfg, boom).run()
    assert result.status == "failed" and result.error_code == "SSI_UNAVAILABLE"
    async with pool.connection() as c:
        n = (await (await c.execute("SELECT count(*) n FROM securities WHERE is_active")).fetchone())["n"]
        last = (await (await c.execute("SELECT status, error_code FROM sync_runs ORDER BY id DESC LIMIT 1")).fetchone())
    assert n == 19 and last == {"status": "failed", "error_code": "SSI_UNAVAILABLE"}
    hits, _ = await q(pool, cfg, "FPT")
    assert hits[0] == ("FPT", "HOSE")  # vẫn phục vụ snapshot cũ


async def test_abnormal_board_is_rejected_without_deactivating(pool, cfg):
    await synced(pool, cfg, {**CATALOG, "HOSE": CATALOG["HOSE"] + filler(40)["HOSE"]})
    cfg2 = cfg.model_copy(update={"sync_min_symbols_per_exchange": 1, "sync_min_ratio_vs_previous": 0.5})
    result = await SyncService(pool, cfg2, fetch_from({**CATALOG, "HOSE": CATALOG["HOSE"][:3]})).run()
    assert result.status == "failed" and "giảm bất thường" in result.error_message
    async with pool.connection() as c:
        n = (await (await c.execute("SELECT count(*) n FROM securities WHERE is_active AND exchange='HOSE'")).fetchone())["n"]
    assert n == 53

    cfg3 = cfg.model_copy(update={"sync_min_symbols_per_exchange": 5})
    result = await SyncService(pool, cfg3, fetch_from(CATALOG)).run()  # UPCOM chỉ có 2 mã < 5
    assert result.status == "failed"


async def test_missing_symbol_becomes_inactive_and_returns(pool, cfg):
    await synced(pool, cfg)
    without_vnm = {**CATALOG, "HOSE": [r for r in CATALOG["HOSE"] if r.symbol != "VNM"]}
    result = await synced(pool, cfg, without_vnm)
    assert result.deactivated == 1
    assert ("VNM", "HOSE") not in (await q(pool, cfg, "VNM"))[0]
    await synced(pool, cfg)
    assert (await q(pool, cfg, "VNM"))[0][0] == ("VNM", "HOSE")


async def test_concurrent_syncs_do_not_overlap(pool, cfg):
    import time

    def slow():
        time.sleep(0.4)
        return {ex: list(rows) for ex, rows in CATALOG.items()}

    a, b = await asyncio.gather(SyncService(pool, cfg, slow).run(), SyncService(pool, cfg, slow).run())
    assert sorted([a.status, b.status]) == ["skipped", "success"]
    async with pool.connection() as c:
        runs = (await (await c.execute("SELECT count(*) n FROM sync_runs")).fetchone())["n"]
    assert runs == 1


async def test_stale_running_row_is_marked_abandoned(pool, cfg):
    async with pool.connection() as c:
        await c.execute("INSERT INTO sync_runs (status) VALUES ('running')")
    await synced(pool, cfg)
    async with pool.connection() as c:
        row = await (await c.execute("SELECT status, error_code FROM sync_runs ORDER BY id LIMIT 1")).fetchone()
    assert row == {"status": "failed", "error_code": "ABANDONED"}


async def test_new_symbols_are_searchable_by_bm25_and_fuzzy_right_after_commit(pool, cfg):
    await synced(pool, cfg)
    assert ("XVT", "UPCOM") not in (await q(pool, cfg, "Xuyen Viet"))[0]  # BM25 là OR theo từ: "Viet" vẫn khớp tên khác
    added = {**CATALOG, "UPCOM": CATALOG["UPCOM"] + [R("UPCOM", "XVT", "Công ty Cổ phần Xuyên Việt Oil", "Trans Viet Oil")]}
    await synced(pool, cfg, added)
    keys, hits = await q(pool, cfg, "xuyen viet")
    assert keys[0] == ("XVT", "UPCOM") and "bm25" in hits[0].matched_by
    keys, hits = await q(pool, cfg, "xuyen vet")  # lỗi gõ: chỉ fuzzy mới bắt được
    assert keys and keys[0] == ("XVT", "UPCOM") and "fuzzy" in hits[0].matched_by


async def test_catch_up_runs_only_when_last_success_predates_latest_6am_slot(pool, cfg):
    from vnstock_mcp.api.scheduler import latest_slot, needs_catch_up
    from vnstock_mcp.infra.ssi import VN_TZ

    svc = SyncService(pool, cfg, fetch_from(CATALOG))
    assert await needs_catch_up(svc)  # chưa từng đồng bộ
    await synced(pool, cfg)
    assert not await needs_catch_up(svc)  # vừa đồng bộ xong
    # Giả lập đã lỡ lịch: lần thành công cuối là 2 ngày trước.
    async with pool.connection() as c:
        await c.execute("UPDATE sync_runs SET finished_at = now() - interval '2 days' WHERE status = 'success'")
    assert await needs_catch_up(svc)
    # Thành công lúc 05:59 sáng nay (trước mốc 06:00 gần nhất) vẫn phải chạy bù; sau 06:00 thì không.
    now = datetime(2026, 11, 27, 7, 0, tzinfo=VN_TZ)
    slot = latest_slot(now, cfg.sync_hour)
    async with pool.connection() as c:
        await c.execute("UPDATE sync_runs SET finished_at = %s WHERE status = 'success'", (slot - timedelta(minutes=1),))
    assert await needs_catch_up(svc, now)
    async with pool.connection() as c:
        await c.execute("UPDATE sync_runs SET finished_at = %s WHERE status = 'success'", (slot + timedelta(minutes=1),))
    assert not await needs_catch_up(svc, now)


# ---------------------------------------------------------------- tìm kiếm


async def test_exact_match_ranks_first_and_prefix_follows(pool, cfg):
    await synced(pool, cfg)
    keys, hits = await q(pool, cfg, "fpt")
    assert keys[0] == ("FPT", "HOSE") and "exact" in hits[0].matched_by
    assert keys[1] == ("FPTS", "HOSE") and "prefix" in hits[1].matched_by
    keys, _ = await q(pool, cfg, "FP")
    assert keys[:2] == [("FPT", "HOSE"), ("FPTS", "HOSE")]


async def test_swapped_letters_find_symbol(pool, cfg):
    await synced(pool, cfg)
    keys, hits = await q(pool, cfg, "FTP")
    assert keys[0] == ("FPT", "HOSE") and "fuzzy" in hits[0].matched_by


async def test_vietnamese_names_with_and_without_diacritics(pool, cfg):
    await synced(pool, cfg)
    for query in ("ngan hang ngoai thuong", "Ngân hàng Ngoại thương", "NGÂN HÀNG NGOẠI THƯƠNG"):
        keys, hits = await q(pool, cfg, query)
        assert keys[0] == ("VCB", "HOSE"), (query, keys)
        assert "bm25" in hits[0].matched_by
    keys, _ = await q(pool, cfg, "hoa phat")
    assert keys[0] == ("HPG", "HOSE")
    keys, _ = await q(pool, cfg, "dau tu va phat trien")
    assert keys[0] == ("BID", "HOSE")


async def test_typo_in_name_is_found_by_fuzzy(pool, cfg):
    await synced(pool, cfg)
    keys, hits = await q(pool, cfg, "ngan hang ngoai thuogn")
    assert ("VCB", "HOSE") in keys[:3]
    keys, hits = await q(pool, cfg, "hoa phatt")
    assert keys[0] == ("HPG", "HOSE") and "fuzzy" in hits[0].matched_by


async def test_many_names_sharing_a_phrase_do_not_drown_the_best_match(pool, cfg):
    """Hồi quy từ danh mục SSI thật: word_similarity bão hòa (hàng chục tên ngân hàng cùng điểm tối đa)
    nên trái phiếu 'Ngân hàng Thương mại Cổ phần ...' từng đẩy VCB khỏi đầu kết quả."""
    bonds = [R("HNX", f"BAB1240{i:02d}", f"Ngân hàng Thương mại Cổ phần Bắc Á (BAB1240{i:02d})", "", "bond") for i in range(40)]
    banks = [R("HOSE", f"B{i:02d}", f"Ngân hàng Thương mại Cổ phần Số {i}", f"Commercial Bank {i}") for i in range(20)]
    vcb = R("HOSE", "VCB", "Ngân hàng Thương mại Cổ phần Ngoại thương Việt Nam", "Joint Stock Commercial Bank For Foreign Trade Of Vietnam")
    await synced(pool, cfg, {"HOSE": banks + [vcb], "HNX": bonds, "UPCOM": CATALOG["UPCOM"]})
    for query in ("ngan hang ngoai thuong", "Ngân hàng Ngoại thương"):
        assert (await q(pool, cfg, query))[0][0] == ("VCB", "HOSE"), query
    assert ("VCB", "HOSE") in (await q(pool, cfg, "ngan hang ngoai thuogn"))[0][:3]  # thêm một lỗi gõ


async def test_exchange_and_type_filters_apply_before_limiting(pool, cfg):
    await synced(pool, cfg, with_filler(150))
    keys, _ = await q(pool, cfg, "ngan hang", exchange="HNX")
    assert ("ACB", "HNX") in keys and all(ex == "HNX" for _, ex in keys)
    keys, _ = await q(pool, cfg, "chung khoan", exchange="HNX")
    assert keys[0] == ("SHS", "HNX") and all(ex == "HNX" for _, ex in keys)
    keys, _ = await q(pool, cfg, "fpt", instrument_type="covered_warrant")
    assert keys[0] == ("CFPT2301", "HOSE")
    assert all(k != ("FPT", "HOSE") for k in keys)
    keys, _ = await q(pool, cfg, "ACB")
    assert set(keys[:2]) == {("ACB", "HOSE"), ("ACB", "HNX")}  # cùng mã trên nhiều sàn đều trả về


async def test_selective_filter_finds_docs_ranked_beyond_bm25_default_limit(pool, cfg, test_db_url):
    """Bộ lọc hẹp phải áp dụng trước khi cắt ứng viên, kể cả khi planner chọn đường chỉ mục BM25."""
    hose = [R("HOSE", f"H{i:04d}", f"Công ty Cổ phần Dược phẩm số {i}", f"Pharma {i}") for i in range(1100)]
    hnx = [R("HNX", f"N{i:03d}", f"Công ty Dược phẩm Hà Nội {i} Tổng hợp thêm nhiều chữ khác nữa", f"Hanoi Pharma {i}") for i in range(3)]
    upcom = [R("UPCOM", "U000", "Công ty Dược phẩm UPCoM", "")]
    await synced(pool, cfg, {"HOSE": hose, "HNX": hnx, "UPCOM": upcom})
    keys, _ = await q(pool, cfg, "duoc pham", exchange="HNX", limit=20)
    assert sorted(keys) == [("N000", "HNX"), ("N001", "HNX"), ("N002", "HNX")]

    q_bm25 = "search_text_norm <@> to_bm25query('duoc pham', 'securities_search_bm25_idx')"
    with psycopg.connect(test_db_url, autocommit=False, row_factory=dict_row) as c:
        c.execute("SET LOCAL enable_seqscan = off")
        c.execute("SET LOCAL enable_bitmapscan = off")
        c.execute("SET LOCAL enable_sort = off")
        sql = f"SELECT symbol FROM securities WHERE is_active AND exchange = 'HNX' ORDER BY {q_bm25} LIMIT 100"
        plan = "\n".join(r["QUERY PLAN"] for r in c.execute("EXPLAIN " + sql).fetchall())
        assert "securities_search_bm25_idx" in plan
        assert len(c.execute(sql).fetchall()) == 3  # HNX xếp sau hơn 1000 mã HOSE nhưng vẫn được trả về


async def test_no_match_and_limits_and_junk(pool, cfg):
    await synced(pool, cfg, with_filler(60))
    assert (await q(pool, cfg, "zzzzqqqq"))[0] == []
    keys, _ = await q(pool, cfg, "cong ty co phan", limit=7)
    assert len(keys) == 7 and len(set(keys)) == 7
    with pytest.raises(Exception) as e:
        await q(pool, cfg, "!!!")
    assert getattr(e.value, "code", "") == "INVALID_INPUT"
    # ký tự đặc biệt của LIKE và SQL không làm hỏng truy vấn
    for nasty in ("100%", "a_b", "'; DROP TABLE securities;--", "a\\b"):
        await q(pool, cfg, nasty)
    async with pool.connection() as c:
        assert (await (await c.execute("SELECT count(*) n FROM securities")).fetchone())["n"] > 0


async def test_results_are_deterministic(pool, cfg):
    await synced(pool, cfg, with_filler(30))
    runs = [(await q(pool, cfg, "ngan hang tmcp"))[0] for _ in range(3)]
    assert runs[0] == runs[1] == runs[2] and runs[0]


async def test_search_requires_a_synced_catalog(pool, cfg):
    with pytest.raises(Exception) as e:
        await q(pool, cfg, "FPT")
    assert e.value.code == "CATALOG_UNAVAILABLE"


async def test_explain_uses_bm25_and_trigram_indexes_on_representative_data(pool, cfg, test_db_url):
    many = {"HOSE": [R("HOSE", f"H{i:04d}", f"Công ty Cổ phần {w} số {i}", f"{w} Company {i}") for i, w in ((i, ["Xây dựng", "Thủy sản", "Dược phẩm", "Vận tải", "Điện lực", "Bất động sản"][i % 6]) for i in range(2500))]}
    await synced(pool, cfg, {**CATALOG, **many})
    with psycopg.connect(test_db_url, autocommit=True, row_factory=dict_row) as c:
        c.execute("ANALYZE securities")
        plan = "\n".join(r["QUERY PLAN"] for r in c.execute(
            "EXPLAIN SELECT symbol FROM securities WHERE is_active AND exchange = %s "
            "ORDER BY search_text_norm <@> to_bm25query(%s, 'securities_search_bm25_idx') LIMIT 100", ("HOSE", "duoc pham")).fetchall())
        print("\nBM25 plan:\n" + plan)
        c.execute("SET enable_seqscan = off")
        trgm = "\n".join(r["QUERY PLAN"] for r in c.execute(
            "EXPLAIN SELECT symbol FROM securities WHERE %s <%% name_vi_norm", ("duoc pham",)).fetchall())
        print("\ntrgm plan:\n" + trgm)
        pref = "\n".join(r["QUERY PLAN"] for r in c.execute(
            "EXPLAIN SELECT symbol FROM securities WHERE symbol_norm LIKE %s", ("FP%",)).fetchall())
        print("\nprefix plan:\n" + pref)
    assert "securities_search_bm25_idx" in plan
    assert "securities_name_vi_trgm_idx" in trgm
    assert "securities_symbol_norm_idx" in pref


# ---------------------------------------------------------------- giá


async def test_resolve_symbols(pool, cfg):
    await synced(pool, cfg)
    svc = PriceService(pool, cfg, lambda *a: None)
    assert (await svc.resolve("fpt")).exchange == "HOSE"
    assert (await svc.resolve("ACB", "HNX")).exchange == "HNX"
    with pytest.raises(AmbiguousSymbol) as e:
        await svc.resolve("ACB")
    assert {c["exchange"] for c in e.value.details["candidates"]} == {"HOSE", "HNX"}
    with pytest.raises(UnknownSymbol):
        await svc.resolve("NOPE")
    with pytest.raises(UnknownSymbol):
        await svc.resolve("FPT", "HNX")
    for sym in ("FUCTVGF4", "BAB126030"):
        with pytest.raises(UnsupportedInstrument):
            await svc.get(sym, None, date(2026, 11, 1), date(2026, 11, 5), "1D")


# ---------------------------------------------------------------- biểu đồ


async def test_chart_store_reuse_expiry_and_cleanup(pool, cfg):
    store = ChartStore(pool, cfg)
    a = await store.create(make_result(8), "candlestick")
    assert not a.reused and store.path(a.chart_id).is_file() and a.url == f"https://stock.example.com/charts/{a.chart_id}.svg"
    # expires_at do đồng hồ của DB tính nên chấp nhận lệch đồng hồ giữa hai máy.
    assert abs((a.expires_at - datetime.now(timezone.utc)).total_seconds() / 86400 - 7) < 0.01
    b = await store.create(make_result(8), "candlestick")
    assert b.reused and b.chart_id == a.chart_id
    c = await store.create(make_result(8), "line")
    assert c.chart_id != a.chart_id and not c.reused
    d = await store.create(make_result(9), "candlestick")  # dữ liệu đổi → file mới
    assert d.chart_id != a.chart_id

    # link sắp hết hạn (< ngưỡng tái dùng) không được tái sử dụng, link cũ giữ nguyên hạn
    async with pool.connection() as conn:
        await conn.execute("UPDATE charts SET expires_at = now() + interval '2 hours' WHERE chart_id = %s", (a.chart_id,))
    e = await store.create(make_result(8), "candlestick")
    assert e.chart_id != a.chart_id and not e.reused
    assert (await store.lookup(a.chart_id))["expires_at"] < datetime.now(timezone.utc) + timedelta(hours=3)

    # dọn dẹp: hết hạn, mất file, mồ côi, file tạm
    async with pool.connection() as conn:
        await conn.execute("UPDATE charts SET expires_at = now() - interval '1 minute' WHERE chart_id = %s", (a.chart_id,))
    store.path(c.chart_id).unlink()  # dòng DB mất file
    orphan = cfg.charts_dir / ("f" * 32 + ".svg")
    orphan.write_text("<svg/>")
    tmp = cfg.charts_dir / (".x.tmp")
    tmp.write_text("x")
    old = (datetime.now().timestamp() - 7200)
    for f in (orphan, tmp):
        os.utime(f, (old, old))
    fresh_orphan = cfg.charts_dir / ("e" * 32 + ".svg")
    fresh_orphan.write_text("<svg/>")  # còn trong thời gian ân hạn, đang được ghi dở có thể
    stats = await store.cleanup()
    assert stats == {"expired": 1, "missing_file": 1, "orphan_files": 1, "temp_files": 1}
    assert not store.path(a.chart_id).exists() and not orphan.exists() and not tmp.exists() and fresh_orphan.exists()
    assert store.path(d.chart_id).is_file() and store.path(e.chart_id).is_file()


async def test_chart_files_survive_pool_restart_and_are_served(pool, cfg, test_db_url):
    """Link tra được sau khi tiến trình khởi động lại: metadata ở DB, file ở thư mục host."""
    import httpx
    from vnstock_mcp.app import create_app

    info = await ChartStore(pool, cfg).create(make_result(6), "line")
    new_pool = make_pool(test_db_url)
    await new_pool.open(wait=True)
    try:
        app = create_app(cfg, pool=new_pool, run_background=False)
        async with app.router.lifespan_context(app):
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t") as client:
                r = await client.get(f"/charts/{info.chart_id}.svg")
                assert r.status_code == 200 and r.content.startswith(b"<svg")
                assert (await client.get(f"/charts/{info.chart_id}.svg", headers={"If-None-Match": r.headers["etag"]})).status_code == 304
    finally:
        await new_pool.close()


async def test_readyz_reflects_snapshot_extensions_and_schema(pool, cfg, test_db_url):
    import httpx
    from vnstock_mcp.app import create_app

    app = create_app(cfg, pool=pool, run_background=False)
    async with app.router.lifespan_context(app):
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t") as client:
            r = await client.get("/readyz")
            assert r.status_code == 503 and r.json()["snapshot"] is False and r.json()["schema"] and r.json()["extensions"]
            await synced(pool, cfg)
            r = await client.get("/readyz")
            body = r.json()
            assert r.status_code == 200 and body["status"] == "ready" and body["catalog_synced_at"]


def test_migration_commits_and_releases_advisory_lock(test_db_url):
    """Regression: env.py từng autobegin một transaction ngoài Alembic nên toàn bộ DDL bị rollback khi đóng kết nối."""
    from vnstock_mcp.infra.db import SCHEMA_HEAD

    with psycopg.connect(test_db_url, autocommit=True) as c:
        assert c.execute("SELECT version_num FROM alembic_version").fetchone()[0] == SCHEMA_HEAD
        assert c.execute("SELECT to_regclass('markets')").fetchone()[0] is not None
        locked = c.execute("SELECT count(*) FROM pg_locks WHERE locktype = 'advisory' AND granted").fetchone()[0]
        assert locked == 0
