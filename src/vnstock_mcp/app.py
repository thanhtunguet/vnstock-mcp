"""Ứng dụng FastAPI: /mcp, /charts/{id}.svg|png, /healthz, /readyz và các tác vụ nền."""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
from datetime import datetime, timezone
from typing import AsyncIterator

from fastapi import FastAPI, Request, Response
from fastapi.responses import JSONResponse
from mcp.server.transport_security import TransportSecuritySettings
from psycopg import errors as pg_errors

from vnstock_mcp.api.auth import extract_api_key, is_mcp_path
from vnstock_mcp.services.api_keys import ApiKeyService
from vnstock_mcp.services.charts import CHART_ID_RE, IMAGE_FORMATS, ChartStore
from vnstock_mcp.core.config import Settings, get_settings
from vnstock_mcp.services.corporate_actions import CorporateActionService
from vnstock_mcp.infra.db import SCHEMA_HEAD, make_pool
from vnstock_mcp.services.indicator_service import IndicatorService
from vnstock_mcp.services.market_overview import MarketOverviewService
from vnstock_mcp.api.mcp_server import Services, build_mcp
from vnstock_mcp.services.prices import PriceService
from vnstock_mcp.services.quotes import QuoteService
from vnstock_mcp.api.ratelimit import SlidingWindowLimiter, client_ip, parse_networks
from vnstock_mcp.api.scheduler import sync_scheduler
from vnstock_mcp.services.search import SearchService
from vnstock_mcp.services.sync import SyncService, last_sync_success

log = logging.getLogger(__name__)
MAX_CACHE_SECONDS = 7 * 24 * 3600
REQUIRED_EXTENSIONS = {"pg_textsearch", "pg_trgm"}


def _yaml_scalar(value: str | int | float | bool | None) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    if value is None:
        return "null"
    if isinstance(value, (int, float)):
        return str(value)
    # JSON string literal cũng là scalar YAML hợp lệ.
    return json.dumps(value, ensure_ascii=False)


def _to_yaml(value: object, indent: int = 0) -> str:
    pad = "  " * indent
    if isinstance(value, dict):
        if not value:
            return "{}"
        lines: list[str] = []
        for k, v in value.items():
            key = json.dumps(str(k), ensure_ascii=False)
            if isinstance(v, (dict, list)):
                lines.append(f"{pad}{key}:")
                lines.append(_to_yaml(v, indent + 1))
            else:
                lines.append(f"{pad}{key}: {_yaml_scalar(v)}")
        return "\n".join(lines)
    if isinstance(value, list):
        if not value:
            return "[]"
        lines = []
        for item in value:
            if isinstance(item, (dict, list)):
                lines.append(f"{pad}-")
                lines.append(_to_yaml(item, indent + 1))
            else:
                lines.append(f"{pad}- {_yaml_scalar(item)}")
        return "\n".join(lines)
    return f"{pad}{_yaml_scalar(value)}"


def _etag_matches(header: str | None, etag: str) -> bool:
    if not header:
        return False
    if header.strip() == "*":
        return True
    candidates = {c.strip().removeprefix("W/") for c in header.split(",")}
    return etag in candidates


async def readiness(pool) -> tuple[bool, dict]:
    checks: dict = {}
    try:
        async with pool.connection() as conn:
            cur = await conn.execute("SELECT version_num FROM alembic_version")
            row = await cur.fetchone()
            app_contract = get_settings().app_contract
            try:
                async with conn.transaction():  # savepoint: bảng chưa có thì không làm hỏng transaction của các truy vấn sau
                    cur = await conn.execute(
                        "SELECT min_app_contract, max_app_contract FROM schema_contract WHERE id"
                    )
                    contract = await cur.fetchone()
                if contract:
                    checks["schema"] = contract["min_app_contract"] <= app_contract <= contract["max_app_contract"]
                else:
                    checks["schema"] = bool(row) and row["version_num"] in {"0001", SCHEMA_HEAD}
            except pg_errors.UndefinedTable:
                checks["schema"] = bool(row) and row["version_num"] in {"0001", SCHEMA_HEAD}
            cur = await conn.execute("SELECT extname FROM pg_extension")
            installed = {r["extname"] for r in await cur.fetchall()}
            checks["extensions"] = REQUIRED_EXTENSIONS <= installed
            cur = await conn.execute("SELECT count(*) AS n FROM securities WHERE is_active")
            active = (await cur.fetchone())["n"]
        synced = await last_sync_success(pool)
        checks["snapshot"] = synced is not None and active > 0
        checks["catalog_synced_at"] = synced.isoformat() if synced else None
        checks["database"] = True
    except Exception as exc:  # noqa: BLE001
        log.warning("readyz lỗi: %s: %s", type(exc).__name__, str(exc)[:200])
        checks.setdefault("database", False)
        checks.setdefault("schema", False)
        checks.setdefault("extensions", False)
        checks.setdefault("snapshot", False)
    ok = all(checks.get(k) for k in ("database", "schema", "extensions", "snapshot"))
    return ok, checks


def transport_security(settings: Settings) -> TransportSecuritySettings:
    if not settings.mcp_allowed_hosts and not settings.mcp_allowed_origins:
        return TransportSecuritySettings(enable_dns_rebinding_protection=False)
    return TransportSecuritySettings(
        enable_dns_rebinding_protection=True,
        allowed_hosts=settings.mcp_allowed_hosts,
        allowed_origins=settings.mcp_allowed_origins,
    )


def _build_services(settings: Settings, db) -> Services:
    prices = PriceService(db, settings)  # dùng chung cho mọi service cần mã và nến
    actions = CorporateActionService(
        prices, settings,
        ttl_past=settings.corporate_actions_ttl_past_seconds, ttl_live=settings.corporate_actions_ttl_live_seconds,
    )
    return Services(
        settings=settings,
        search=SearchService(db, settings),
        prices=prices,
        charts=ChartStore(db, settings),
        quotes=QuoteService(
            prices, settings,
            ttl_live=settings.quote_cache_ttl_live_seconds, ttl_final=settings.quote_cache_ttl_final_seconds,
        ),
        corporate_actions=actions,
        market_overview=MarketOverviewService(
            settings,
            ttl_final=settings.market_overview_ttl_final_seconds, ttl_live=settings.market_overview_ttl_live_seconds,
        ),
        indicators=IndicatorService(prices, extra_holidays=settings.market_extra_holidays, corporate_actions=actions),
        api_keys=ApiKeyService(db),
    )


def create_app(settings: Settings | None = None, *, pool=None, services: Services | None = None, run_background: bool = True) -> FastAPI:
    settings = settings or get_settings()
    state: dict = {}

    def get_services() -> Services:
        return state["services"]

    mcp = build_mcp(get_services)
    mcp_app = mcp.streamable_http_app(
        streamable_http_path="/mcp",
        stateless_http=True,
        json_response=True,
        transport_security=transport_security(settings),
    )
    chart_limiter = SlidingWindowLimiter(settings.chart_rate_limit_per_second, 1.0)
    mcp_limiter = SlidingWindowLimiter(settings.mcp_rate_limit_per_minute, 60.0)
    trusted = parse_networks(settings.trusted_proxies)

    @contextlib.asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        own_pool = pool is None
        db = pool or make_pool(settings.database_url)
        if own_pool:
            await db.open(wait=False)
        svc = services or _build_services(settings, db)
        state.update(services=svc, pool=db)
        tasks: list[asyncio.Task] = []
        if run_background:
            if settings.sync_enabled:
                tasks.append(asyncio.create_task(sync_scheduler(SyncService(db, settings)), name="sync-scheduler"))
            tasks.append(asyncio.create_task(_cleanup_loop(svc.charts, settings), name="chart-cleanup"))
        try:
            async with mcp.session_manager.run():
                yield
        finally:
            for t in tasks:
                t.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
            if own_pool:
                await db.close()

    app = FastAPI(
        title="VNStock MCP",
        version="0.1.0",
        lifespan=lifespan,
        docs_url="/api/docs",
        redoc_url=None,
        openapi_url="/api/swagger.json",
    )

    @app.middleware("http")
    async def mcp_auth_and_rate_limit(request: Request, call_next):
        if not is_mcp_path(request.url.path):
            return await call_next(request)

        api_keys = getattr(state.get("services"), "api_keys", None)
        rate_key = f"ip:{client_ip(request, trusted)}"

        if settings.mcp_auth_enabled and api_keys is not None:
            try:
                locked = await api_keys.has_active_keys()
            except Exception:
                log.exception("không kiểm tra được api_keys; từ chối /mcp")
                return JSONResponse({"error": "unauthorized"}, status_code=401)
            if locked:
                secret = extract_api_key(request)
                record = await api_keys.verify(secret) if secret else None
                if record is None:
                    return JSONResponse(
                        {"error": "unauthorized"},
                        status_code=401,
                        headers={"WWW-Authenticate": "Bearer"},
                    )
                rate_key = f"key:{record.id}"

        wait = mcp_limiter.check(rate_key)
        if wait:
            return JSONResponse({"error": "rate_limited"}, status_code=429, headers={"Retry-After": str(wait)})
        return await call_next(request)

    @app.get("/api/swagger.yaml", include_in_schema=False)
    async def openapi_yaml() -> Response:
        payload = _to_yaml(app.openapi()) + "\n"
        return Response(payload, media_type="application/yaml")

    @app.get("/healthz")
    async def healthz() -> dict:
        return {"status": "ok"}

    @app.get("/readyz")
    async def readyz() -> JSONResponse:
        ok, checks = await readiness(state["pool"])
        return JSONResponse({"status": "ready" if ok else "not_ready", **checks}, status_code=200 if ok else 503)

    async def serve_chart(chart_id: str, image_format: str, request: Request) -> Response:
        wait = chart_limiter.check(client_ip(request, trusted))
        if wait:
            return JSONResponse({"error": "rate_limited"}, status_code=429, headers={"Retry-After": str(wait)})
        if not CHART_ID_RE.match(chart_id):
            return JSONResponse({"error": "not_found"}, status_code=404)
        store = get_services().charts
        row = await store.lookup(chart_id)
        remaining = int((row["expires_at"] - datetime.now(timezone.utc)).total_seconds()) if row else 0
        if not row or remaining <= 0:
            return JSONResponse({"error": "not_found"}, status_code=404)
        if not store.path(chart_id, image_format).is_file():  # chart_id có thật nhưng được tạo ở định dạng khác
            return JSONResponse({"error": "not_found"}, status_code=404)
        headers = {
            "ETag": row["etag"],
            "Cache-Control": f"private, max-age={min(remaining, MAX_CACHE_SECONDS)}",
            "X-Content-Type-Options": "nosniff",
            "Content-Security-Policy": "default-src 'none'; style-src 'unsafe-inline'; sandbox",
        }
        if _etag_matches(request.headers.get("if-none-match"), row["etag"]):
            return Response(status_code=304, headers=headers)
        try:
            payload = await asyncio.to_thread(store.path(chart_id, image_format).read_bytes)
        except FileNotFoundError:  # file bị xóa giữa hai lần kiểm tra
            return JSONResponse({"error": "not_found"}, status_code=404)
        return Response(payload, media_type=IMAGE_FORMATS[image_format], headers=headers)

    @app.get("/charts/{chart_id}.svg")
    async def get_chart_svg(chart_id: str, request: Request) -> Response:
        return await serve_chart(chart_id, "svg", request)

    @app.get("/charts/{chart_id}.png")
    async def get_chart_png(chart_id: str, request: Request) -> Response:
        return await serve_chart(chart_id, "png", request)

    # MCP đặt sau các route khác; session manager do lifespan ở trên khởi động.
    app.mount("/", mcp_app)
    return app


async def _cleanup_loop(store: ChartStore, settings: Settings) -> None:
    while True:
        try:
            stats = await store.cleanup()
            if any(stats.values()):
                log.info("Dọn biểu đồ: %s", stats)
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001
            log.exception("Dọn biểu đồ thất bại")
        await asyncio.sleep(settings.chart_cleanup_interval_seconds)
