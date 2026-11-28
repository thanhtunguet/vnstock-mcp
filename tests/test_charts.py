import re
import xml.etree.ElementTree as ET

import pytest

from conftest import make_bars, make_result
from vnstock_mcp.services.charts import PNG_SCALE, W, H, _nice_ticks, make_cache_key, render_image, render_png, render_svg
from vnstock_mcp.services.charts import _spread, _x_label
from vnstock_mcp.core.errors import NoPriceData
from vnstock_mcp.services.prices import INTERVALS
from vnstock_mcp.infra.ssi import PriceSeries


@pytest.mark.parametrize("chart_type", ["candlestick", "line"])
@pytest.mark.parametrize("interval", INTERVALS)
def test_svg_is_valid_xml_and_self_contained(chart_type, interval):
    svg = render_svg(make_result(12, interval), chart_type)
    root = ET.fromstring(svg)
    assert root.tag.endswith("svg")
    assert "http://" not in svg.replace("http://www.w3.org/2000/svg", "")
    assert "<script" not in svg and "href" not in svg
    assert "FPT" in svg and "HOSE" in svg and "nghìn VND" in svg and f"({interval})" in svg
    if interval == "1D":
        assert "2026-11-02" in svg


def test_labels_are_escaped():
    svg = render_svg(make_result(3), "line")
    assert "&lt;Cổ phần&gt;" in svg and "&amp;" in svg
    ET.fromstring(svg)


def test_point_unit_label():
    assert "điểm" in render_svg(make_result(3, unit="point"), "line")


def test_single_bar_and_flat_prices_do_not_crash():
    result = make_result(1)
    b = result.series.bars[0]
    flat = type(b)(b.time, 10, 10, 10, 10, 0)
    result = type(result)(result.security, "1D", result.start, result.end, PriceSeries([flat], "thousand_vnd", result.series.fetched_at, "unknown"))
    for t in ("candlestick", "line"):
        ET.fromstring(render_svg(result, t))
    assert "nan" not in render_svg(result, "line").lower().replace("tspan", "")


def test_empty_data_raises():
    result = make_result(1)
    empty = type(result)(result.security, "1D", result.start, result.end, PriceSeries([], "thousand_vnd", result.series.fetched_at, "unknown"))
    with pytest.raises(NoPriceData):
        render_svg(empty, "line")


def test_cache_key_depends_on_filters_data_and_type():
    a = make_result(5)
    assert make_cache_key(a, "line") == make_cache_key(make_result(5), "line")
    assert make_cache_key(a, "line") != make_cache_key(a, "candlestick")
    assert make_cache_key(a, "line") != make_cache_key(make_result(6), "line")
    assert re.fullmatch(r"[0-9a-f]{64}", make_cache_key(a, "line"))


def test_nice_ticks_cover_range():
    ticks = _nice_ticks(47.3, 52.1)
    assert ticks and all(47.3 <= t <= 52.1 for t in ticks)
    assert _nice_ticks(5, 5)  # khoảng suy biến không gây lỗi


def _guides(svg: str) -> dict[str, tuple[float, float]]:
    """Với mỗi nhãn Cao/Thấp/Đóng: (y đường gióng, y ô nhãn trên trục)."""
    root = ET.fromstring(svg)
    ns = {"s": "http://www.w3.org/2000/svg"}
    dashed = [e for e in root.iterfind("s:line", ns) if e.get("stroke-dasharray")]
    tags = [e for e in root.iterfind("s:rect", ns) if e.get("rx") == "2"]
    names = [t.text.split()[0] for t in root.iterfind("s:text", ns) if t.text and t.text.split()[0] in ("Cao", "Thấp", "Đóng")]
    assert len(dashed) == len(tags) == len(names) == 3
    return {
        n: (float(d.get("y1")), float(t.get("y")) + float(t.get("height")) / 2) for n, d, t in zip(names, dashed, tags)
    }


@pytest.mark.parametrize("chart_type", ["candlestick", "line"])
def test_guides_connect_extremes_and_last_close_to_price_axis(chart_type):
    result = make_result(12)
    svg = render_svg(result, chart_type)
    bars = result.series.bars
    hi = max(b.high if chart_type == "candlestick" else b.close for b in bars)
    lo = min(b.low if chart_type == "candlestick" else b.close for b in bars)
    for label, value in (("Cao", hi), ("Thấp", lo), ("Đóng", bars[-1].close)):
        assert f"{label} {value:,.2f}" in svg
    g = _guides(svg)
    assert g["Cao"][0] < g["Đóng"][0] <= g["Thấp"][0]  # trục y hướng xuống: giá cao nằm trên


def test_tags_do_not_overlap_when_prices_are_close():
    ys = [100.0, 101.0, 103.0]
    out = _spread(ys, 70.0, 400.0)
    assert all(b - a >= 16 - 1e-9 for a, b in zip(sorted(out), sorted(out)[1:]))
    out = _spread([395.0, 396.0, 397.0], 70.0, 400.0)  # sát đáy: phải kéo ngược lên
    assert max(out) <= 400.0 and all(b - a >= 16 - 1e-9 for a, b in zip(sorted(out), sorted(out)[1:]))


def test_x_labels_follow_interval():
    r5 = make_result(3, "5m")
    assert _x_label(r5.series.bars[0], "5m") == "11-25 09:15"
    assert _x_label(r5.series.bars[0], "5m", single_day=True) == "09:15"
    assert _x_label(make_result(2, "1M").series.bars[0], "1M") == "2026-01"
    assert _x_label(make_result(2, "1W").series.bars[0], "1W") == "2026-01-05"


PNG_MAGIC = b"\x89PNG\r\n\x1a\n"


def _png_size(data: bytes) -> tuple[int, int]:
    return int.from_bytes(data[16:20], "big"), int.from_bytes(data[20:24], "big")


@pytest.mark.parametrize("chart_type", ["candlestick", "line"])
@pytest.mark.parametrize("interval", INTERVALS)
def test_png_is_valid_image_scaled_from_svg(chart_type, interval):
    png = render_png(make_result(12, interval), chart_type)
    assert png.startswith(PNG_MAGIC)
    assert _png_size(png) == (W * PNG_SCALE, H * PNG_SCALE)


def test_png_contains_rendered_content_not_blank():
    """Nến xanh/đỏ và chữ phải xuất hiện: ảnh thật nặng gấp nhiều lần ảnh nền trắng cùng kích thước."""
    blank = resvg_blank()
    png = render_png(make_result(30), "candlestick")
    assert len(png) > 3 * len(blank)
    assert png != render_png(make_result(30), "line")


def resvg_blank() -> bytes:
    import resvg_py

    svg = f'<svg xmlns="http://www.w3.org/2000/svg" width="{W}" height="{H}"><rect width="{W}" height="{H}" fill="#fff"/></svg>'
    return bytes(resvg_py.svg_to_bytes(svg_string=svg, zoom=PNG_SCALE))


def test_render_image_dispatches_by_format_and_rejects_unknown():
    result = make_result(5)
    assert render_image(result, "line", "svg").startswith(b"<svg")
    assert render_image(result, "line", "png").startswith(PNG_MAGIC)
    with pytest.raises(ValueError):
        render_image(result, "line", "gif")


def test_png_empty_data_raises():
    result = make_result(1)
    empty = type(result)(result.security, "1D", result.start, result.end, PriceSeries([], "thousand_vnd", result.series.fetched_at, "unknown"))
    with pytest.raises(NoPriceData):
        render_png(empty, "line")


def test_cache_key_depends_on_image_format():
    a = make_result(5)
    assert make_cache_key(a, "line") == make_cache_key(a, "line", "svg")
    assert make_cache_key(a, "line", "svg") != make_cache_key(a, "line", "png")


def test_svg_font_fallbacks_cover_renderers_without_system_ui():
    svg = render_svg(make_result(3), "line")
    assert "DejaVu Sans" in svg and "Arial" in svg and svg.count("font-family") == 1


# ---------------------------------------------------------------- ChartStore với pool giả


class _Cur:
    def __init__(self, rows):
        self.rows = rows

    async def fetchone(self):
        return self.rows[0] if self.rows else None

    async def fetchall(self):
        return self.rows


class _Conn:
    def __init__(self, db):
        self.db = db

    async def execute(self, sql, params=()):
        from datetime import datetime, timezone

        if sql.startswith("SELECT chart_id, expires_at"):
            hit = [r for r in self.db.rows if r["cache_key"] == params[0]]
            return _Cur(hit[:1])
        if sql.startswith("INSERT"):
            chart_id, cache_key, _ttl, data_as_of, bar_count, etag = params
            row = {"chart_id": chart_id, "cache_key": cache_key, "expires_at": datetime(2030, 1, 1, tzinfo=timezone.utc),
                   "data_as_of": data_as_of, "bar_count": bar_count, "etag": etag}
            self.db.rows.append(row)
            return _Cur([row])
        if sql.startswith("DELETE FROM charts WHERE expires_at"):
            gone = [r for r in self.db.rows if r.get("expired")]
            self.db.rows = [r for r in self.db.rows if not r.get("expired")]
            return _Cur(gone)
        if sql.startswith("SELECT chart_id FROM charts"):
            return _Cur(list(self.db.rows))
        if sql.startswith("DELETE FROM charts WHERE chart_id"):
            self.db.rows = [r for r in self.db.rows if r["chart_id"] not in params[0]]
            return _Cur([])
        raise AssertionError(sql)


class _FakePool:
    def __init__(self):
        self.rows: list[dict] = []

    def connection(self):
        import contextlib

        @contextlib.asynccontextmanager
        async def ctx():
            yield _Conn(self)

        return ctx()


async def test_store_writes_each_format_with_matching_extension_url_and_cache(settings):
    from vnstock_mcp.services.charts import ChartStore

    pool = _FakePool()
    store = ChartStore(pool, settings)
    result = make_result(8)
    svg = await store.create(result, "candlestick")  # mặc định svg
    png = await store.create(result, "candlestick", "png")
    assert (svg.image_format, png.image_format) == ("svg", "png") and svg.chart_id != png.chart_id
    assert svg.url == f"https://stock.example.com/charts/{svg.chart_id}.svg"
    assert png.url == f"https://stock.example.com/charts/{png.chart_id}.png"
    assert store.path(svg.chart_id).read_bytes().startswith(b"<svg")
    assert store.path(png.chart_id, "png").read_bytes().startswith(PNG_MAGIC)
    assert not store.path(png.chart_id, "svg").exists()
    again = await store.create(result, "candlestick", "png")  # cùng định dạng: tái dùng, không vẽ lại
    assert again.reused and again.chart_id == png.chart_id and again.url == png.url
    with pytest.raises(ValueError):
        await store.create(result, "candlestick", "gif")
    with pytest.raises(ValueError):
        store.path(png.chart_id, "gif")


async def test_cleanup_handles_png_expired_missing_and_orphans(settings):
    import os
    import time

    from vnstock_mcp.services.charts import ChartStore

    pool = _FakePool()
    store = ChartStore(pool, settings)
    expired = await store.create(make_result(8), "line", "png")
    kept = await store.create(make_result(9), "line", "png")
    lost = await store.create(make_result(10), "line", "png")
    next(r for r in pool.rows if r["chart_id"] == expired.chart_id)["expired"] = True
    store.path(lost.chart_id, "png").unlink()
    orphan = settings.charts_dir / ("f" * 32 + ".png")
    orphan.write_bytes(PNG_MAGIC)
    os.utime(orphan, (time.time() - 7200,) * 2)
    stats = await store.cleanup()
    assert stats == {"expired": 1, "missing_file": 1, "orphan_files": 1, "temp_files": 0}
    assert not store.path(expired.chart_id, "png").exists() and not orphan.exists()
    assert store.path(kept.chart_id, "png").is_file()
