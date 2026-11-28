import re
import xml.etree.ElementTree as ET

import pytest

from conftest import make_bars, make_result
from vnstock_mcp.services.charts import _nice_ticks, make_cache_key, render_svg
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
