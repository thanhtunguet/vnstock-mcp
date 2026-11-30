"""DB-backed feature flags with environment fallback."""

from __future__ import annotations

import json
import os
from typing import Any


async def get_flag(pool, key: str, default: Any) -> Any:
    try:
        async with pool.connection() as conn:
            cur = await conn.execute("SELECT value FROM feature_flags WHERE key = %s", (key,))
            row = await cur.fetchone()
            if row:
                return row["value"]
    except Exception:
        pass
    env_name = "FLAG_" + key.upper().replace(".", "_")
    raw = os.getenv(env_name)
    if raw is None:
        return default
    try:
        return json.loads(raw)
    except json.JSONDecodeError:
        return raw
