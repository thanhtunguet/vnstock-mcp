"""Đồng bộ danh mục chứng khoán từ SSI vào PostgreSQL."""

from __future__ import annotations

import asyncio
import json
import logging
from dataclasses import dataclass, field
from typing import Callable

from psycopg_pool import AsyncConnectionPool

from vnstock_mcp.core.config import Settings
from vnstock_mcp.core.errors import DomainError
from vnstock_mcp.core.normalize import normalize_symbol, normalize_text
from vnstock_mcp.infra.ssi import EXCHANGES, SecurityRow, fetch_catalog

log = logging.getLogger(__name__)

# Khóa advisory dùng chung cho scheduler và CLI.
SYNC_LOCK_KEY = 0x564E5359  # "VNSY"

_UPSERT = """
INSERT INTO securities (exchange, symbol, name_vi, name_en, instrument_type, is_active, last_seen_at,
                        symbol_norm, name_vi_norm, name_en_norm, search_text_norm)
VALUES (%(exchange)s, %(symbol)s, %(name_vi)s, %(name_en)s, %(instrument_type)s, true, now(),
        %(symbol_norm)s, %(name_vi_norm)s, %(name_en_norm)s, %(search_text_norm)s)
ON CONFLICT (exchange, symbol) DO UPDATE SET
    name_vi = EXCLUDED.name_vi,
    name_en = EXCLUDED.name_en,
    instrument_type = EXCLUDED.instrument_type,
    is_active = true,
    last_seen_at = EXCLUDED.last_seen_at,
    symbol_norm = EXCLUDED.symbol_norm,
    name_vi_norm = EXCLUDED.name_vi_norm,
    name_en_norm = EXCLUDED.name_en_norm,
    search_text_norm = EXCLUDED.search_text_norm
"""


@dataclass
class SyncResult:
    status: str  # success | failed | skipped
    counts: dict[str, int] = field(default_factory=dict)
    deactivated: int = 0
    run_id: int | None = None
    error_code: str | None = None
    error_message: str | None = None


def row_params(row: SecurityRow) -> dict[str, str]:
    symbol_norm = normalize_symbol(row.symbol)
    name_vi_norm = normalize_text(row.name_vi)
    name_en_norm = normalize_text(row.name_en)
    return {
        "exchange": row.exchange,
        "symbol": row.symbol,
        "name_vi": row.name_vi,
        "name_en": row.name_en,
        "instrument_type": row.instrument_type,
        "symbol_norm": symbol_norm,
        "name_vi_norm": name_vi_norm,
        "name_en_norm": name_en_norm,
        "search_text_norm": " ".join(p for p in (normalize_text(symbol_norm), name_vi_norm, name_en_norm) if p),
    }


class SyncService:
    def __init__(
        self,
        pool: AsyncConnectionPool,
        settings: Settings,
        fetch: Callable[[], dict[str, list[SecurityRow]]] = fetch_catalog,
    ) -> None:
        self.pool = pool
        self.settings = settings
        self._fetch = fetch

    async def run(self) -> SyncResult:
        async with self.pool.connection() as conn:
            cur = await conn.execute("SELECT pg_try_advisory_lock(%s) AS locked", (SYNC_LOCK_KEY,))
            if not (await cur.fetchone())["locked"]:
                log.info("Đã có tiến trình đồng bộ khác đang chạy, bỏ qua.")
                return SyncResult(status="skipped", error_code="LOCKED", error_message="Đồng bộ khác đang chạy")
            try:
                return await self._run_locked(conn)
            finally:
                try:
                    await conn.execute("SELECT pg_advisory_unlock(%s)", (SYNC_LOCK_KEY,))
                except Exception:  # noqa: BLE001 - kết nối hỏng tự nhả khóa khi đóng phiên
                    log.warning("Không nhả được advisory lock, kết nối sẽ bị loại khỏi pool", exc_info=True)
                    await conn.close()

    async def _run_locked(self, conn) -> SyncResult:
        # Đang giữ khóa nên mọi dòng 'running' còn lại là của tiến trình đã chết.
        await conn.execute(
            "UPDATE sync_runs SET status='failed', finished_at=now(), error_code='ABANDONED', "
            "error_message='Tiến trình đồng bộ bị gián đoạn' WHERE status='running'"
        )
        cur = await conn.execute("INSERT INTO sync_runs (status) VALUES ('running') RETURNING id")
        run_id = (await cur.fetchone())["id"]
        try:
            catalog = await asyncio.to_thread(self._fetch)
            previous = await self._previous_counts(conn)
            self._validate(catalog, previous)
            counts, deactivated = await self._write(conn, run_id, catalog)
        except Exception as exc:  # noqa: BLE001
            code = exc.code if isinstance(exc, DomainError) else "SYNC_FAILED"
            message = (exc.message if isinstance(exc, DomainError) else f"{type(exc).__name__}: {exc}")[:500]
            log.error("Đồng bộ danh mục thất bại (%s): %s", code, message)
            await conn.execute(
                "UPDATE sync_runs SET status='failed', finished_at=now(), error_code=%s, error_message=%s WHERE id=%s",
                (code, message, run_id),
            )
            return SyncResult(status="failed", run_id=run_id, error_code=code, error_message=message)
        log.info("Đồng bộ danh mục xong: %s, ngừng hoạt động %d mã", counts, deactivated)
        return SyncResult(status="success", counts=counts, deactivated=deactivated, run_id=run_id)

    async def _previous_counts(self, conn) -> dict[str, int]:
        cur = await conn.execute("SELECT counts FROM sync_runs WHERE status='success' ORDER BY finished_at DESC LIMIT 1")
        row = await cur.fetchone()
        return dict(row["counts"]) if row else {}

    def _validate(self, catalog: dict[str, list[SecurityRow]], previous: dict[str, int]) -> None:
        s = self.settings
        for exchange in EXCHANGES:
            rows = catalog.get(exchange)
            if rows is None:
                raise ValueError(f"thiếu sàn {exchange}")
            n = len(rows)
            if n < s.sync_min_symbols_per_exchange:
                raise ValueError(f"sàn {exchange} chỉ có {n} mã, thấp hơn ngưỡng {s.sync_min_symbols_per_exchange}")
            prev = previous.get(exchange)
            if prev and n < prev * s.sync_min_ratio_vs_previous:
                raise ValueError(f"sàn {exchange} giảm bất thường từ {prev} xuống {n} mã")

    async def _write(self, conn, run_id: int, catalog: dict[str, list[SecurityRow]]) -> tuple[dict[str, int], int]:
        counts = {ex: len(rows) for ex, rows in catalog.items()}
        async with conn.transaction():
            cur = conn.cursor()
            await cur.executemany(_UPSERT, [row_params(r) for rows in catalog.values() for r in rows])
            # Mã vắng mặt trong snapshot hợp lệ này (last_seen_at cũ hơn thời điểm transaction) bị ngừng hoạt động.
            cur = await conn.execute(
                "UPDATE securities SET is_active=false "
                "WHERE is_active AND exchange = ANY(%s) AND last_seen_at < now()",
                (list(catalog),),
            )
            deactivated = cur.rowcount
            await conn.execute(
                "UPDATE sync_runs SET status='success', finished_at=now(), counts=%s::jsonb WHERE id=%s",
                (json.dumps(counts), run_id),
            )
        return counts, deactivated


async def last_sync_success(pool: AsyncConnectionPool):
    async with pool.connection() as conn:
        cur = await conn.execute("SELECT max(finished_at) AS at FROM sync_runs WHERE status='success'")
        return (await cur.fetchone())["at"]
