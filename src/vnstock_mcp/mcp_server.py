"""MCP tools: search_symbols, get_price_history, render_price_chart."""

from __future__ import annotations

import json
import logging
from dataclasses import dataclass
from datetime import date, datetime
from typing import Annotated, Any, Callable, Literal

from mcp.server.mcpserver import MCPServer
from mcp_types import CallToolResult, ResourceLink, TextContent, ToolAnnotations
from pydantic import BaseModel, Field

from .charts import ChartStore
from .config import Settings
from .errors import DomainError, InvalidInput
from .prices import SPEC_BY_CODE, PriceResult, PriceService, interval_help
from .search import SearchService, matched_by_list
from .ssi import EXCHANGES, SOURCE, VN_TZ

log = logging.getLogger(__name__)

Exchange = Literal["HOSE", "HNX", "UPCOM"]
InstrumentType = Literal["stock", "etf", "fund", "covered_warrant", "bond", "future", "index", "other"]
Interval = Literal["1m", "3m", "5m", "15m", "1H", "1D", "1W", "1M"]  # phải khớp prices.INTERVAL_SPECS (có test)
ChartType = Literal["candlestick", "line"]
MatchedBy = Literal["exact", "prefix", "bm25", "fuzzy"]
DATE_PATTERN = r"^\d{4}-\d{2}-\d{2}$"


@dataclass
class Services:
    settings: Settings
    search: SearchService
    prices: PriceService
    charts: ChartStore


class SymbolItem(BaseModel):
    symbol: str
    exchange: Exchange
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
    volume: int


class PriceMetadata(BaseModel):
    source: Literal["ssi"]
    symbol: str
    exchange: Exchange
    interval: Interval
    start_date: str
    end_date: str
    fetched_at: datetime
    data_as_of: datetime | None = Field(description="Thời điểm của nến cuối cùng; null nếu không có dữ liệu.")
    timezone: str
    price_unit: Literal["thousand_vnd", "point"] = Field(description="thousand_vnd: nghìn đồng; point: điểm (chỉ số, phái sinh).")
    adjustment_status: Literal["unknown", "adjusted", "unadjusted"]


class PriceHistoryOutput(BaseModel):
    bars: list[PriceBarOut]
    metadata: PriceMetadata


class ChartOutput(BaseModel):
    url: str = Field(description="Link tuyệt đối tới file SVG.")
    mime_type: Literal["image/svg+xml"]
    expires_at: datetime
    bar_count: int
    data_as_of: datetime
    metadata: PriceMetadata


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


def _metadata(result: PriceResult) -> PriceMetadata:
    s = result.security
    return PriceMetadata(
        source=SOURCE,  # type: ignore[arg-type]
        symbol=s.symbol,
        exchange=s.exchange,  # type: ignore[arg-type]
        interval=result.interval,  # type: ignore[arg-type]
        start_date=result.start.isoformat(),
        end_date=result.end.isoformat(),
        fetched_at=result.series.fetched_at,
        data_as_of=result.data_as_of,
        timezone="Asia/Ho_Chi_Minh",
        price_unit=result.series.price_unit,  # type: ignore[arg-type]
        adjustment_status=result.series.adjustment_status,  # type: ignore[arg-type]
    )


def _bars(result: PriceResult) -> list[PriceBarOut]:
    by_date = SPEC_BY_CODE[result.interval].period
    out = []
    for b in result.series.bars:
        t = b.time.astimezone(VN_TZ)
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
            "Tìm mã chứng khoán Việt Nam (HOSE, HNX, UPCoM), lấy giá lịch sử OHLCV từ SSI và tạo link biểu đồ SVG. "
            "Dùng search_symbols để xác định mã và sàn trước khi lấy giá. Giá cổ phiếu tính theo nghìn VND. "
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
    ) -> Annotated[CallToolResult, SearchSymbolsOutput]:
        svc = get_services()
        try:
            hits, synced_at = await svc.search.search(query, exchange=exchange, instrument_type=instrument_type, limit=limit)
        except DomainError as exc:
            return _fail(exc)
        return _ok(
            SearchSymbolsOutput(
                items=[
                    SymbolItem(
                        symbol=h.symbol, exchange=h.exchange, name_vi=h.name_vi, name_en=h.name_en,  # type: ignore[arg-type]
                        instrument_type=h.instrument_type, matched_by=matched_by_list(h),  # type: ignore[arg-type]
                    )
                    for h in hits
                ],
                catalog_synced_at=synced_at,
            )
        )

    async def _price(symbol: str, exchange: str | None, start_date: str, end_date: str, interval: str) -> PriceResult:
        svc = get_services()
        return await svc.prices.get(symbol, exchange, _parse_date(start_date, "start_date"), _parse_date(end_date, "end_date"), interval)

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
    ) -> Annotated[CallToolResult, PriceHistoryOutput]:
        try:
            result = await _price(symbol, exchange, start_date, end_date, interval)
        except DomainError as exc:
            return _fail(exc)
        return _ok(PriceHistoryOutput(bars=_bars(result), metadata=_metadata(result)))

    @mcp.tool(
        title="Vẽ biểu đồ giá (SVG)",
        description=(
            "Tạo biểu đồ nến hoặc đường dạng SVG và trả link tuyệt đối (hết hạn sau 7 ngày) để hiển thị cho người dùng; "
            "cần số liệu để phân tích thì dùng get_price_history. "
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
        chart_type: Annotated[ChartType, Field(description="candlestick (nến) hoặc line (đường đóng cửa).")] = "candlestick",
    ) -> Annotated[CallToolResult, ChartOutput]:
        svc = get_services()
        try:
            result = await _price(symbol, exchange, start_date, end_date, interval)
            info = await svc.charts.create(result, chart_type)
        except DomainError as exc:
            return _fail(exc)
        s = result.security
        link = ResourceLink(
            type="resource_link",
            name=f"{s.symbol}-{s.exchange}-{result.interval}.svg",
            title=f"Biểu đồ {s.symbol} ({s.exchange}) {result.start} → {result.end}",
            uri=info.url,
            mimeType="image/svg+xml",
        )
        out = ChartOutput(
            url=info.url, mime_type="image/svg+xml", expires_at=info.expires_at, bar_count=info.bar_count,
            data_as_of=info.data_as_of, metadata=_metadata(result),
        )
        return _ok(out, [link])

    return mcp
