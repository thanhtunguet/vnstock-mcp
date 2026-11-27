import re
import xml.etree.ElementTree as ET

import pytest

from conftest import make_bars, make_result
from vnstock_mcp.charts import _nice_ticks, make_cache_key, render_svg
from vnstock_mcp.errors import NoPriceData
from vnstock_mcp.ssi import PriceSeries


@pytest.mark.parametrize("chart_type", ["candlestick", "line"])
@pytest.mark.parametrize("interval", ["1D", "5m"])
def test_svg_is_valid_xml_and_self_contained(chart_type, interval):
    svg = render_svg(make_result(12, interval), chart_type)
    root = ET.fromstring(svg)
    assert root.tag.endswith("svg")
    assert "http://" not in svg.replace("http://www.w3.org/2000/svg", "")
    assert "<script" not in svg and "href" not in svg
    assert "FPT" in svg and "HOSE" in svg and "nghìn VND" in svg and "2026-11-02" in svg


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
