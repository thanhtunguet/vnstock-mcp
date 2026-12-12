"""MCP tools: search_symbols, get_price_history, render_price_chart, get_market_session, get_quote,
get_corporate_actions, get_market_overview, compute_indicators."""

from __future__ import annotations

import json
import logging
from dataclasses import dataclass
from zoneinfo import ZoneInfo
from datetime import date, datetime
from typing import TYPE_CHECKING, Annotated, Any, Callable, Literal

from mcp.server.mcpserver import MCPServer
from mcp_types import CallToolResult, ResourceLink, TextContent, ToolAnnotations
from pydantic import BaseModel, Field

from vnstock_mcp.services import corporate_actions as ca_mod
from vnstock_mcp.services import indicator_service as ind_mod
from vnstock_mcp.services import market_overview as mo_mod
from vnstock_mcp.services import quotes as quotes_mod
from vnstock_mcp.services.charts import IMAGE_FORMATS, ChartStore
from vnstock_mcp.core.config import Settings
from vnstock_mcp.services.corporate_actions import CorporateActionService, CorporateActionsOutput, EventType
from vnstock_mcp.core.errors import DomainError, InvalidInput
from vnstock_mcp.services.indicator_service import IndicatorService, IndicatorsOutput, IndicatorSpec
from vnstock_mcp.services.market_calendar import market_session_snapshot
from vnstock_mcp.services.market_overview import MarketOverviewOutput, MarketOverviewService
from vnstock_mcp.core.price_models import Exchange, Interval, PriceMetadata, _metadata  # noqa: F401 - re-export
from vnstock_mcp.services.prices import SPEC_BY_CODE, PriceResult, PriceService, interval_help
from vnstock_mcp.services.quotes import QuoteOutput, QuoteService
from vnstock_mcp.services.search import SearchService, matched_by_list
from vnstock_mcp.infra.ssi import EXCHANGES, SOURCE, VN_TZ
from vnstock_mcp.services.api_keys import ApiKeyService

log = logging.getLogger(__name__)

InstrumentType = Literal["stock", "etf", "fund", "covered_warrant", "bond", "future", "index", "commodity", "other"]
MarketCode = Literal["vn_equity", "global_commodity"]
SourceCode = Literal["auto", "ssi", "fhsc"]
ChartType = Literal["candlestick", "line"]
ChartFormat = Literal["svg", "png"]
MatchedBy = Literal["exact", "prefix", "bm25", "fuzzy"]
DATE_PATTERN = r"^\d{4}-\d{2}-\d{2}$"


@dataclass
class Services:
    settings: Settings
    search: SearchService
    prices: PriceService
    charts: ChartStore
    quotes: QuoteService
    corporate_actions: CorporateActionService
    market_overview: MarketOverviewService
    indicators: IndicatorService
    api_keys: ApiKeyService | None = None


class SymbolItem(BaseModel):
    symbol: str
    exchange: Exchange | None
    market: str = "vn_equity"
    venue: str | None = None
    quote_currency: str = "VND"
    name_vi: str
    name_en: str
    instrument_type: InstrumentType
    matched_by: list[MatchedBy] = Field(description="Lý do khớp: exact (trùng mã), prefix (tiền tố mã), bm25 (từ khóa), fuzzy (gần đúng).")


class SearchSymbolsOutput(BaseModel):
    items: list[SymbolItem]
    catalog_synced_at: datetime = Field(description="Thời điểm đồng bộ danh mục thành công gần nhất.")


class PriceBarOut(BaseModel):
    date: str | None = Field(
        None,
        description="Chỉ có ở khung 1D/1W/1M. YYYY-MM-DD: ngày giao dịch (1D), thứ Hai đầu tuần (1W) hoặc mùng 1 của tháng (1M).",
    )
    timestamp: str | None = Field(
        None, description="Chỉ có ở khung trong ngày (1m, 3m, 5m, 15m, 1H). Thời điểm của nến, ISO 8601 giờ Việt Nam."
    )
    open: float
    high: float
    low: float
    close: float
    volume: int | None = Field(description="null khi nguồn không có khối lượng (vàng giao ngay).")


class PriceHistoryOutput(BaseModel):
    bars: list[PriceBarOut]
    metadata: PriceMetadata


class ChartOutput(BaseModel):
    url: str = Field(description="Link tuyệt đối tới file ảnh (đuôi .svg hoặc .png theo image_format).")
    image_format: ChartFormat = Field(description="svg: gửi link cho người dùng; png: tải ảnh từ url rồi gửi dạng ảnh.")
    mime_type: Literal["image/svg+xml", "image/png"]
    expires_at: datetime
    bar_count: int
    data_as_of: datetime
    metadata: PriceMetadata


class ExchangeSessionOut(BaseModel):
    exchange: Exchange
    phase: str = Field(
        description="pre_open, ato, continuous, lunch_break, atc, put_through, post_close, closed hoặc non_trading_day."
    )
    phase_label_vi: str
    phase_ends_at: datetime | None = Field(description="Thời điểm phiên hiện tại kết thúc; null khi pre_open, closed hoặc non_trading_day.")
    next_phase: str
    next_phase_label_vi: str
    next_phase_starts_at: datetime = Field(description="Giờ nghỉ trưa thì là 13:00 cùng ngày; sau giờ đóng cửa hoặc ngày nghỉ thì là 09:00 của ngày giao dịch kế tiếp.")


class SettlementOut(BaseModel):
    trade_date: str
    shares_arrive_date: str = Field(description="Ngày cổ phiếu mua về tài khoản (T+2 mặc định).")
    shares_sellable_from: datetime = Field(description="Thời điểm sớm nhất bán được cổ phiếu mua trong trade_date.")
    cash_from_sale_date: str = Field(description="Ngày tiền bán cổ phiếu về tài khoản.")


class MarketSessionOutput(BaseModel):
    now: datetime = Field(description="Giờ Việt Nam hiện tại của server.")
    is_trading_day: bool
    holiday_name: str | None = None
    exchanges: list[ExchangeSessionOut]
    previous_trading_day: str
    next_trading_day: str
    last_closed_session: str = Field(description="Ngày giao dịch gần nhất đã qua 15:00; dữ liệu ngày này đã chốt.")
    today_bar_state: Literal["final", "in_progress"] = Field(description="Nến ngày của hôm nay: in_progress khi hôm nay là ngày giao dịch và chưa tới 15:00.")
    settlement: SettlementOut
    holiday_calendar_complete: bool = Field(description="false khi ngày liên quan nằm ngoài các năm có lịch nghỉ lễ; khi đó ngày lễ có thể bị tính nhầm là ngày giao dịch.")
    holiday_calendar_covered_until: str


def _session_out(snap: Any) -> MarketSessionOutput:
    st = snap.settlement
    return MarketSessionOutput(
        now=snap.now,
        is_trading_day=snap.is_trading_day,
        holiday_name=snap.holiday_name,
        exchanges=[
            ExchangeSessionOut(
                exchange=e.exchange, phase=e.phase, phase_label_vi=e.phase_label_vi, phase_ends_at=e.phase_ends_at,  # type: ignore[arg-type]
                next_phase=e.next_phase, next_phase_label_vi=e.next_phase_label_vi, next_phase_starts_at=e.next_phase_starts_at,
            )
            for e in snap.exchanges
        ],
        previous_trading_day=snap.previous_trading_day.isoformat(),
        next_trading_day=snap.next_trading_day.isoformat(),
        last_closed_session=snap.last_closed_session.isoformat(),
        today_bar_state=snap.today_bar_state,
        settlement=SettlementOut(
            trade_date=st.trade_date.isoformat(), shares_arrive_date=st.shares_arrive_date.isoformat(),
            shares_sellable_from=st.shares_sellable_from, cash_from_sale_date=st.cash_from_sale_date.isoformat(),
        ),
        holiday_calendar_complete=snap.holiday_calendar_complete,
        holiday_calendar_covered_until=snap.holiday_calendar_covered_until.isoformat(),
    )


MARKET_SESSION_DESCRIPTION = (
    "Cho biết thị trường đang ở phiên nào (khớp lệnh liên tục, nghỉ trưa, ATC...) theo từng sàn HOSE, HNX, UPCOM, hôm nay có giao dịch không, "
    "ngày giao dịch trước/sau, phiên gần nhất đã chốt dữ liệu, và lịch thanh toán T+2: mua vào trade_date thì cổ phiếu về và bán được lúc nào. "
    "HÃY GỌI TOOL NÀY TRƯỚC khi nói về 'hôm nay', 'phiên hiện tại' hoặc khi diễn giải dữ liệu giá còn đang chạy (today_bar_state). "
    "trade_date (YYYY-MM-DD, tùy chọn) là ngày mua để tính T+2; mặc định là hôm nay nếu là ngày giao dịch, ngược lại là ngày giao dịch kế tiếp; "
    "không phải ngày giao dịch thì trả INVALID_INPUT. Lịch nghỉ lễ cấu hình sẵn theo thông báo của HOSE/HNX; khi holiday_calendar_complete=false "
    "thì lịch nghỉ lễ của năm đó chưa có và kết quả có thể coi nhầm ngày lễ là ngày giao dịch. Chỉ tính toán, không gọi SSI. Không bao gồm phái sinh."
)


INTERVAL_FIELD = Field(
    description=(
        "Khung nến, mỗi nến gộp OHLCV trong một khoảng thời gian. " + interval_help() + ". "
        "Mặc định 1D. Khung càng nhỏ thì khoảng ngày tối đa càng ngắn."
    )
)


def _parse_date(value: str, field: str) -> date:
    try:
        return date.fromisoformat(value)
    except ValueError:
        raise InvalidInput(f"{field} phải có dạng YYYY-MM-DD hợp lệ, nhận được '{value[:20]}'.") from None


def _bars(result: PriceResult) -> list[PriceBarOut]:
    by_date = SPEC_BY_CODE[result.interval].period
    tz = ZoneInfo("America/New_York") if result.security.market == "global_commodity" else VN_TZ
    out = []
    for b in result.series.bars:
        t = b.time.astimezone(tz)
        out.append(
            PriceBarOut(
                date=t.date().isoformat() if by_date else None,
                timestamp=None if by_date else t.isoformat(),
                open=b.open, high=b.high, low=b.low, close=b.close, volume=b.volume,
            )
        )
    return out


def _ok(model: BaseModel, extra: list[Any] | None = None) -> CallToolResult:
    data = model.model_dump(mode="json")
    return CallToolResult(
        content=[TextContent(type="text", text=json.dumps(data, ensure_ascii=False, separators=(",", ":"))), *(extra or [])],
        structured_content=data,
    )


def _fail(exc: DomainError) -> CallToolResult:
    error = {"code": exc.code, "message": exc.message, **({"details": exc.details} if exc.details else {})}
    return CallToolResult(
        content=[TextContent(type="text", text=json.dumps({"error": error}, ensure_ascii=False, separators=(",", ":")))],
        structured_content={"error": error},
        is_error=True,
    )


def build_mcp(get_services: Callable[[], Services]) -> MCPServer:
    mcp = MCPServer(
        name="vnstock",
        title="VNStock",
        version="0.1.0",
        instructions=(
            "Dữ liệu chứng khoán Việt Nam (HOSE, HNX, UPCoM) từ SSI: tìm mã, báo giá, giá lịch sử OHLCV, biểu đồ SVG hoặc PNG, chỉ báo kỹ thuật, "
            "sự kiện doanh nghiệp và tổng quan thị trường. Thứ tự gợi ý: get_market_session (biết phiên hiện tại, dữ liệu nào đã chốt) → "
            "search_symbols (xác định mã và sàn) → các tool dữ liệu (get_quote, get_price_history, compute_indicators, get_corporate_actions, "
            "get_market_overview, render_price_chart). Giá cổ phiếu tính theo nghìn VND, giá trị giao dịch tính theo VND, chỉ số tính theo điểm. "
            "Nến 1D/1W/1M đã điều chỉnh theo quyền (adjusted), nến trong ngày chưa (unadjusted): quanh ngày không hưởng quyền của nến trong ngày, kiểm tra get_corporate_actions. "
            "get_price_history và render_price_chart hỗ trợ nhiều khung nến (1m, 3m, 5m, 15m, 1H, 1D, 1W, 1M) "
            "với khoảng ngày tối đa khác nhau theo từng khung; xem tham số interval của hai tool đó."
        ),
    )
    read_only = ToolAnnotations(readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=True)

    @mcp.tool(
        title="Tìm mã chứng khoán",
        description=(
            "Tìm mã theo mã chính xác, tiền tố, hoặc tên công ty (có dấu/không dấu, chấp nhận lỗi gõ nhẹ) trên danh mục "
            "HOSE, HNX và UPCoM. Danh mục gồm cả trái phiếu, chứng quyền và phái sinh có tên giống tên công ty; "
            "khi tìm cổ phiếu theo tên hãy đặt instrument_type='stock'."
        ),
        annotations=ToolAnnotations(readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=False),
    )
    async def search_symbols(
        query: Annotated[str, Field(min_length=1, max_length=100, description="Mã hoặc tên cần tìm, ví dụ 'FPT' hoặc 'ngan hang ngoai thuong'.")],
        exchange: Annotated[Exchange | None, Field(description="Chỉ tìm trên sàn này.")] = None,
        instrument_type: Annotated[InstrumentType | None, Field(description="Chỉ lấy loại chứng khoán này.")] = None,
        limit: Annotated[int, Field(ge=1, le=50, description="Số kết quả tối đa.")] = 20,
        market: Annotated[MarketCode, Field(description="Thị trường; mặc định vn_equity.")] = "vn_equity",
    ) -> Annotated[CallToolResult, SearchSymbolsOutput]:
        svc = get_services()
        try:
            hits, synced_at = await svc.search.search(query, exchange=exchange, instrument_type=instrument_type, limit=limit, market=market)
        except DomainError as exc:
            return _fail(exc)
        return _ok(
            SearchSymbolsOutput(
                items=[
                    SymbolItem(
                        symbol=h.symbol, exchange=h.exchange, name_vi=h.name_vi, name_en=h.name_en,  # type: ignore[arg-type]
                        instrument_type=h.instrument_type, matched_by=matched_by_list(h), market=h.market, venue=h.venue, quote_currency=h.quote_currency,  # type: ignore[arg-type]
                    )
                    for h in hits
                ],
                catalog_synced_at=synced_at,
            )
        )

    async def _price(
        symbol: str,
        exchange: str | None,
        start_date: str,
        end_date: str,
        interval: str,
        market: str = "vn_equity",
        source: str = "auto",
    ) -> PriceResult:
        svc = get_services()
        return await svc.prices.get(
            symbol,
            exchange,
            _parse_date(start_date, "start_date"),
            _parse_date(end_date, "end_date"),
            interval,
            market=market,
            source=source,
        )

    @mcp.tool(
        title="Lấy giá lịch sử",
        description=(
            "Lấy nến OHLCV (mở, cao, thấp, đóng, khối lượng) tăng dần theo thời gian, với khung nến tùy chọn qua interval: "
            "nến phút (1m, 3m, 5m, 15m), giờ (1H), ngày (1D), tuần (1W) hoặc tháng (1M). "
            "Chọn khung theo mục đích: soi diễn biến trong phiên thì dùng khung phút/giờ trên khoảng ngắn; "
            "xem xu hướng dài thì dùng 1D/1W/1M trên khoảng dài. "
            "start_date và end_date dạng YYYY-MM-DD, tính cả hai đầu theo giờ Việt Nam; mỗi khung có khoảng ngày tối đa riêng ("
            + interval_help()
            + "). Vượt giới hạn trả RANGE_TOO_LARGE kèm details.max_days: hãy thu hẹp khoảng ngày hoặc đổi sang khung lớn hơn. "
            "Nến trong ngày có trường timestamp, nến ngày/tuần/tháng có trường date. "
            "Ngày nghỉ và cuối tuần không có nến; khoảng không có giao dịch trả bars rỗng."
        ),
        annotations=read_only,
    )
    async def get_price_history(
        symbol: Annotated[str, Field(min_length=1, max_length=20, description="Mã chứng khoán, ví dụ 'FPT'.")],
        start_date: Annotated[str, Field(pattern=DATE_PATTERN, description="Ngày bắt đầu YYYY-MM-DD (tính cả ngày này).")],
        end_date: Annotated[str, Field(pattern=DATE_PATTERN, description="Ngày kết thúc YYYY-MM-DD (tính cả ngày này).")],
        exchange: Annotated[Exchange | None, Field(description="Sàn, bắt buộc khi mã trùng giữa các sàn.")] = None,
        interval: Annotated[Interval, INTERVAL_FIELD] = "1D",
        market: Annotated[MarketCode, Field(description="Thị trường; mặc định vn_equity.")] = "vn_equity",
        source: Annotated[SourceCode, Field(description="Nguồn dữ liệu; auto theo router.")] = "auto",
    ) -> Annotated[CallToolResult, PriceHistoryOutput]:
        try:
            result = await _price(symbol, exchange, start_date, end_date, interval, market, source)
        except DomainError as exc:
            return _fail(exc)
        return _ok(PriceHistoryOutput(bars=_bars(result), metadata=_metadata(result)))

    @mcp.tool(
        title="Vẽ biểu đồ giá (SVG hoặc PNG)",
        description=(
            "Tạo biểu đồ nến hoặc đường dạng SVG hoặc PNG và trả link tuyệt đối (hết hạn sau 7 ngày); "
            "cần số liệu để phân tích thì dùng get_price_history. "
            "image_format chọn định dạng và cũng là cách giao ảnh cho người dùng: 'svg' (mặc định) nhẹ, vector, "
            "dùng khi kênh chat hiển thị được link/SVG, hãy gửi link; 'png' dùng khi kênh chỉ nhận ảnh raster "
            "(Telegram, Zalo, Slack...), hãy tải ảnh từ url rồi gửi dưới dạng ảnh đính kèm chứ không gửi link. "
            "Nhận cùng symbol, exchange, start_date, end_date và interval (đủ các khung 1m đến 1M, cùng giới hạn khoảng ngày) "
            "như get_price_history. Biểu đồ có lưới giá, khối lượng, đường gióng từ giá cao nhất, thấp nhất và giá đóng cửa "
            "cuối ra trục giá. Trả NO_PRICE_DATA nếu không có dữ liệu."
        ),
        annotations=ToolAnnotations(readOnlyHint=False, destructiveHint=False, idempotentHint=True, openWorldHint=True),
    )
    async def render_price_chart(
        symbol: Annotated[str, Field(min_length=1, max_length=20, description="Mã chứng khoán, ví dụ 'FPT'.")],
        start_date: Annotated[str, Field(pattern=DATE_PATTERN, description="Ngày bắt đầu YYYY-MM-DD (tính cả ngày này).")],
        end_date: Annotated[str, Field(pattern=DATE_PATTERN, description="Ngày kết thúc YYYY-MM-DD (tính cả ngày này).")],
        exchange: Annotated[Exchange | None, Field(description="Sàn, bắt buộc khi mã trùng giữa các sàn.")] = None,
        interval: Annotated[Interval, INTERVAL_FIELD] = "1D",
        market: Annotated[MarketCode, Field(description="Thị trường; mặc định vn_equity.")] = "vn_equity",
        source: Annotated[SourceCode, Field(description="Nguồn dữ liệu; auto theo router.")] = "auto",
        chart_type: Annotated[ChartType, Field(description="candlestick (nến) hoặc line (đường đóng cửa).")] = "candlestick",
        image_format: Annotated[ChartFormat, Field(description="svg (mặc định; gửi link) hoặc png (tải ảnh từ url rồi gửi dạng ảnh).")] = "svg",
    ) -> Annotated[CallToolResult, ChartOutput]:
        svc = get_services()
        try:
            result = await _price(symbol, exchange, start_date, end_date, interval, market, source)
            info = await svc.charts.create(result, chart_type, image_format)
        except DomainError as exc:
            return _fail(exc)
        s = result.security
        mime = IMAGE_FORMATS[image_format]
        link = ResourceLink(
            type="resource_link",
            name=f"{s.symbol}-{s.exchange}-{result.interval}.{image_format}",
            title=f"Biểu đồ {s.symbol} ({s.exchange}) {result.start} → {result.end}",
            uri=info.url,
            mimeType=mime,
        )
        out = ChartOutput(
            url=info.url, image_format=image_format, mime_type=mime, expires_at=info.expires_at, bar_count=info.bar_count,
            data_as_of=info.data_as_of, metadata=_metadata(result),
        )
        return _ok(out, [link])

    no_world = ToolAnnotations(readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=False)

    @mcp.tool(title="Phiên giao dịch và lịch T+2", description=MARKET_SESSION_DESCRIPTION, annotations=no_world)
    async def get_market_session(
        trade_date: Annotated[str | None, Field(pattern=DATE_PATTERN, description="Ngày mua YYYY-MM-DD để tính T+2; bỏ trống thì dùng hôm nay hoặc ngày giao dịch kế tiếp.")] = None,
    ) -> Annotated[CallToolResult, MarketSessionOutput]:
        svc = get_services()
        try:
            day = _parse_date(trade_date, "trade_date") if trade_date else None
            snap = market_session_snapshot(
                datetime.now(VN_TZ), day, svc.settings.market_extra_holidays,
                svc.settings.settlement_cycle_days, svc.settings.shares_sellable_time,
            )
        except DomainError as exc:
            return _fail(exc)
        return _ok(_session_out(snap))

    @mcp.tool(title="Báo giá và thanh khoản phiên gần nhất", description=quotes_mod.TOOL_DESCRIPTION, annotations=read_only)
    async def get_quote(
        symbol: Annotated[str, Field(min_length=1, max_length=20, description="Mã chứng khoán, ví dụ 'FPT'.")],
        exchange: Annotated[Exchange | None, Field(description="Sàn, bắt buộc khi mã trùng giữa các sàn.")] = None,
    ) -> Annotated[CallToolResult, QuoteOutput]:
        try:
            out = await get_services().quotes.get(symbol, exchange)
        except DomainError as exc:
            return _fail(exc)
        return _ok(out)

    @mcp.tool(title="Sự kiện doanh nghiệp", description=ca_mod.TOOL_DESCRIPTION, annotations=read_only)
    async def get_corporate_actions(
        symbol: Annotated[str | None, Field(min_length=1, max_length=20, description="Mã chứng khoán; bỏ trống để xem cả thị trường (khoảng tối đa 14 ngày).")] = None,
        exchange: Annotated[Exchange | None, Field(description="Sàn; khi có symbol dùng để phân biệt mã trùng, khi không có symbol dùng để lọc.")] = None,
        start_date: Annotated[str | None, Field(pattern=DATE_PATTERN, description="Ngày bắt đầu YYYY-MM-DD.")] = None,
        end_date: Annotated[str | None, Field(pattern=DATE_PATTERN, description="Ngày kết thúc YYYY-MM-DD.")] = None,
        event_types: Annotated[list[EventType] | None, Field(description="Chỉ lấy các loại sự kiện này; bỏ trống là tất cả.")] = None,
    ) -> Annotated[CallToolResult, CorporateActionsOutput]:
        try:
            out = await get_services().corporate_actions.get(
                symbol, exchange,
                _parse_date(start_date, "start_date") if start_date else None,
                _parse_date(end_date, "end_date") if end_date else None,
                event_types,
            )
        except DomainError as exc:
            return _fail(exc)
        return _ok(out)

    @mcp.tool(title="Tổng quan thị trường theo chỉ số", description=mo_mod.TOOL_DESCRIPTION, annotations=read_only)
    async def get_market_overview(
        indices: Annotated[list[str] | None, Field(max_length=mo_mod.MAX_INDICES, description="Mã chỉ số (tối đa 6), mặc định VNINDEX, VN30, HNXINDEX, UPCOMINDEX.")] = None,
        trading_date: Annotated[str | None, Field(pattern=DATE_PATTERN, description="Ngày giao dịch cuối YYYY-MM-DD; mặc định là phiên gần nhất.")] = None,
        days: Annotated[int, Field(ge=1, le=mo_mod.MAX_DAYS, description="Số phiên giao dịch liên tiếp kết thúc ở trading_date.")] = 1,
    ) -> Annotated[CallToolResult, MarketOverviewOutput]:
        try:
            day = _parse_date(trading_date, "trading_date") if trading_date else None
            out = await get_services().market_overview.overview(indices, day, days)
        except DomainError as exc:
            return _fail(exc)
        return _ok(out)

    @mcp.tool(title="Chỉ báo kỹ thuật", description=ind_mod.TOOL_DESCRIPTION, annotations=read_only)
    async def compute_indicators(
        symbol: Annotated[str, Field(min_length=1, max_length=20, description="Mã chứng khoán, ví dụ 'FPT'.")],
        exchange: Annotated[Exchange | None, Field(description="Sàn, bắt buộc khi mã trùng giữa các sàn.")] = None,
        interval: Annotated[Interval, INTERVAL_FIELD] = "1D",
        indicators: Annotated[list[IndicatorSpec] | None, Field(max_length=ind_mod.MAX_INDICATORS, description=ind_mod.INDICATORS_FIELD_DESCRIPTION)] = None,
        end_date: Annotated[str | None, Field(pattern=DATE_PATTERN, description=ind_mod.END_DATE_FIELD_DESCRIPTION)] = None,
        lookback: Annotated[int, Field(ge=ind_mod.MIN_LOOKBACK, le=ind_mod.MAX_LOOKBACK, description=ind_mod.LOOKBACK_FIELD_DESCRIPTION)] = ind_mod.DEFAULT_LOOKBACK,
        market: Annotated[MarketCode, Field(description="Thị trường; mặc định vn_equity.")] = "vn_equity",
        source: Annotated[SourceCode, Field(description="Nguồn dữ liệu; auto theo router.")] = "auto",
    ) -> Annotated[CallToolResult, IndicatorsOutput]:
        try:
            out = await get_services().indicators.compute(symbol, exchange, interval, indicators, end_date, lookback, market=market, source=source)
        except DomainError as exc:
            return _fail(exc)
        return _ok(out)

    return mcp
