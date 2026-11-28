"""Lịch đồng bộ 06:00 giờ Việt Nam, chạy bù khi khởi động và dọn biểu đồ định kỳ."""

from __future__ import annotations

import asyncio
import logging
from datetime import datetime, time, timedelta

from vnstock_mcp.infra.ssi import VN_TZ
from vnstock_mcp.services.sync import SyncService, last_sync_success

log = logging.getLogger(__name__)
RETRY_AFTER_FAILURE = timedelta(minutes=30)


def latest_slot(now: datetime, hour: int) -> datetime:
    """Mốc đồng bộ gần nhất không muộn hơn `now` (giờ Việt Nam)."""
    now = now.astimezone(VN_TZ)
    slot = datetime.combine(now.date(), time(hour), tzinfo=VN_TZ)
    return slot if slot <= now else slot - timedelta(days=1)


def next_slot(now: datetime, hour: int) -> datetime:
    return latest_slot(now, hour) + timedelta(days=1)


async def needs_catch_up(service: SyncService, now: datetime | None = None) -> bool:
    now = now or datetime.now(VN_TZ)
    last = await last_sync_success(service.pool)
    return last is None or last < latest_slot(now, service.settings.sync_hour)


async def sync_scheduler(service: SyncService) -> None:
    hour = service.settings.sync_hour
    run_now = await needs_catch_up(service)
    while True:
        if run_now:
            try:
                result = await service.run()
                failed = result.status == "failed"
            except Exception:  # noqa: BLE001
                log.exception("Lỗi không lường trước khi đồng bộ")
                failed = True
            if failed:
                now = datetime.now(VN_TZ)
                delay = min(RETRY_AFTER_FAILURE, next_slot(now, hour) - now).total_seconds()
                await asyncio.sleep(max(delay, 60))
                run_now = True
                continue
        now = datetime.now(VN_TZ)
        await asyncio.sleep(max((next_slot(now, hour) - now).total_seconds(), 1))
        run_now = True
