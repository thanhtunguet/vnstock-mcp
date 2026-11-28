from datetime import datetime

import httpx
import pytest
from fastapi import FastAPI

from conftest import make_result
from vnstock_mcp.app import _etag_matches, create_app
from vnstock_mcp.api.scheduler import latest_slot, next_slot
from vnstock_mcp.infra.ssi import VN_TZ


def test_slots_are_6am_vietnam_time():
    before = datetime(2026, 11, 27, 5, 59, tzinfo=VN_TZ)
    after = datetime(2026, 11, 27, 6, 0, 1, tzinfo=VN_TZ)
    assert latest_slot(before, 6) == datetime(2026, 11, 26, 6, 0, tzinfo=VN_TZ)
    assert latest_slot(after, 6) == datetime(2026, 11, 27, 6, 0, tzinfo=VN_TZ)
    assert next_slot(before, 6) == datetime(2026, 11, 27, 6, 0, tzinfo=VN_TZ)
    # Đầu vào UTC được quy đổi sang giờ Việt Nam: 22:30 UTC = 05:30 +07 hôm sau.
    from datetime import timezone

    assert next_slot(datetime(2026, 11, 26, 22, 30, tzinfo=timezone.utc), 6) == datetime(2026, 11, 27, 6, 0, tzinfo=VN_TZ)


def test_etag_matching():
    assert _etag_matches('"abc"', '"abc"')
    assert _etag_matches('W/"abc", "zzz"', '"abc"')
    assert _etag_matches("*", '"abc"')
    assert not _etag_matches('"nope"', '"abc"')
    assert not _etag_matches(None, '"abc"')


async def test_mcp_tools_list_contract(settings):
    app: FastAPI = create_app(settings, pool=object(), services=object(), run_background=False)
    async with app.router.lifespan_context(app):
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
            headers = {"Accept": "application/json, text/event-stream", "Content-Type": "application/json"}
            init = {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "t", "version": "0"}}}
            r = await client.post("/mcp", json=init, headers=headers)
            assert r.status_code == 200, r.text
            r = await client.post("/mcp", json={"jsonrpc": "2.0", "id": 2, "method": "tools/list"}, headers=headers)
            assert r.status_code == 200, r.text
            tools = {t["name"]: t for t in r.json()["result"]["tools"]}
    assert set(tools) == {
        "search_symbols", "get_price_history", "render_price_chart", "get_market_session", "get_quote",
        "get_corporate_actions", "get_market_overview", "compute_indicators",
    }
    for name, tool in tools.items():
        assert "outputSchema" in tool, name
        assert tool["annotations"]["idempotentHint"] is True, name
        assert tool["annotations"]["destructiveHint"] is False, name
    for name in ("get_market_session", "get_quote", "get_corporate_actions", "get_market_overview", "compute_indicators"):
        assert tools[name]["annotations"]["readOnlyHint"] is True, name
    assert tools["get_market_session"]["annotations"]["openWorldHint"] is False
    for name in ("get_quote", "get_corporate_actions", "get_market_overview", "compute_indicators"):
        assert tools[name]["annotations"]["openWorldHint"] is True, name
    assert "TRƯỚC" in tools["get_market_session"]["description"]
    ca = tools["get_corporate_actions"]["inputSchema"]["properties"]["event_types"]
    from vnstock_mcp.infra.ssi import CORPORATE_EVENT_TYPES

    assert set(ca["anyOf"][0]["items"]["enum"]) == set(CORPORATE_EVENT_TYPES)
    lb = tools["compute_indicators"]["inputSchema"]["properties"]["lookback"]
    assert (lb["minimum"], lb["maximum"], lb["default"]) == (1, 60, 5)
    assert tools["compute_indicators"]["inputSchema"]["properties"]["indicators"]["anyOf"][0]["maxItems"] == 8
    mo = tools["get_market_overview"]["inputSchema"]["properties"]
    assert mo["days"]["maximum"] == 10 and mo["indices"]["anyOf"][0]["maxItems"] == 6
    assert tools["compute_indicators"]["inputSchema"]["properties"]["interval"]["enum"] == ["1m", "3m", "5m", "15m", "1H", "1D", "1W", "1M"]
    assert tools["search_symbols"]["annotations"]["readOnlyHint"] is True
    assert tools["get_price_history"]["annotations"]["readOnlyHint"] is True
    props = tools["search_symbols"]["inputSchema"]["properties"]
    assert props["limit"]["maximum"] == 50 and props["limit"]["default"] == 20
    assert set(props["exchange"]["anyOf"][0]["enum"]) == {"HOSE", "HNX", "UPCOM"}
    from vnstock_mcp.services.prices import INTERVAL_SPECS, INTERVALS

    for name in ("get_price_history", "render_price_chart"):
        interval = tools[name]["inputSchema"]["properties"]["interval"]
        assert interval["enum"] == list(INTERVALS) and interval["default"] == "1D"
        # AI chỉ đọc được mô tả: mỗi khung và giới hạn ngày của nó phải xuất hiện trong đó
        for spec in INTERVAL_SPECS:
            assert f"{spec.code} = {spec.label} (tối đa {spec.max_days} ngày)" in interval["description"]
    assert "interval" in tools["get_price_history"]["description"] and "RANGE_TOO_LARGE" in tools["get_price_history"]["description"]
    assert "outputSchema" in tools["render_price_chart"]
    fmt = tools["render_price_chart"]["inputSchema"]["properties"]["image_format"]
    assert fmt["enum"] == ["svg", "png"] and fmt["default"] == "svg"
    chart_desc = tools["render_price_chart"]["description"]
    assert "png" in chart_desc and "gửi link" in chart_desc and "ảnh đính kèm" in chart_desc
    out = tools["render_price_chart"]["outputSchema"]["properties"]
    assert out["image_format"]["enum"] == ["svg", "png"] and out["mime_type"]["enum"] == ["image/svg+xml", "image/png"]
    assert set(tools["search_symbols"]["outputSchema"]["$defs"]["SymbolItem"]["properties"]["matched_by"]["items"]["enum"]) == {"exact", "prefix", "bm25", "fuzzy"}


async def test_swagger_docs_and_openapi_endpoints(settings):
    app: FastAPI = create_app(settings, pool=object(), services=object(), run_background=False)
    async with app.router.lifespan_context(app):
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
            docs = await client.get("/api/docs")
            assert docs.status_code == 200
            assert docs.headers["content-type"].startswith("text/html")
            assert "/api/swagger.json" in docs.text

            spec_json = await client.get("/api/swagger.json")
            assert spec_json.status_code == 200
            assert spec_json.headers["content-type"].startswith("application/json")
            assert spec_json.json()["openapi"].startswith("3.")

            spec_yaml = await client.get("/api/swagger.yaml")
            assert spec_yaml.status_code == 200
            assert spec_yaml.headers["content-type"].startswith("application/yaml")
            assert "openapi" in spec_yaml.text


async def _call_tool(app, name, arguments):
    async with app.router.lifespan_context(app):
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
            headers = {"Accept": "application/json, text/event-stream", "Content-Type": "application/json"}
            init = {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "t", "version": "0"}}}
            await client.post("/mcp", json=init, headers=headers)
            body = {"jsonrpc": "2.0", "id": 2, "method": "tools/call", "params": {"name": name, "arguments": arguments}}
            return (await client.post("/mcp", json=body, headers=headers)).json()["result"]


async def test_get_market_session_tool_call(settings):
    from types import SimpleNamespace

    app: FastAPI = create_app(settings, pool=object(), services=SimpleNamespace(settings=settings), run_background=False)
    result = await _call_tool(app, "get_market_session", {"trade_date": "2026-11-26"})
    assert not result.get("isError")
    data = result["structuredContent"]
    assert [e["exchange"] for e in data["exchanges"]] == ["HOSE", "HNX", "UPCOM"]
    assert data["settlement"]["shares_arrive_date"] == "2026-11-30"  # mua thứ Năm → thứ Hai
    assert data["last_closed_session"] <= data["now"][:10]


async def test_get_market_session_rejects_non_trading_day(settings):
    from types import SimpleNamespace

    app: FastAPI = create_app(settings, pool=object(), services=SimpleNamespace(settings=settings), run_background=False)
    result = await _call_tool(app, "get_market_session", {"trade_date": "2026-11-28"})  # thứ Bảy
    assert result["isError"] is True
    assert result["structuredContent"]["error"]["code"] == "INVALID_INPUT"
