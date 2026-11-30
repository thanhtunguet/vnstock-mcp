"""DB-backed feature flags with environment fallback."""

from __future__ import annotations

import json
import logging
import os
from typing import Any

from psycopg import errors as pg_errors

log = logging.getLogger(__name__)


def as_bool(value: Any) -> bool:
    if isinstance(value, str):
        return value.strip().lower() in {"1", "true", "yes", "on"}
    return bool(value)


async def market_enabled(pool, market: str) -> bool:
    """Cờ `market.<code>.enabled`. `vn_equity` luôn bật; thị trường khác mặc định tắt cho tới khi bật bằng cờ."""
    if market == "vn_equity":
        return True
    return as_bool(await get_flag(pool, f"market.{market}.enabled", False))


async def get_flag(pool, key: str, default: Any) -> Any:
    try:
        async with pool.connection() as conn:
            cur = await conn.execute("SELECT value FROM feature_flags WHERE key = %s", (key,))
            row = await cur.fetchone()
            if row:
                return row["value"]
    except pg_errors.UndefinedTable:
        pass  # chưa chạy migration 0002: dùng env/mặc định
    except Exception as exc:  # noqa: BLE001
        log.warning("Không đọc được feature flag %s, dùng env/mặc định: %s: %s", key, type(exc).__name__, str(exc)[:200])
    env_name = "FLAG_" + key.upper().replace(".", "_")
    raw = os.getenv(env_name)
    if raw is None:
        return default
    try:
        return json.loads(raw)
    except json.JSONDecodeError:
        return raw
