"""Quản lý API key: tạo, liệt kê, thu hồi, xác minh (chỉ lưu SHA-256)."""

from __future__ import annotations

import hashlib
import secrets
import time
from dataclasses import dataclass
from datetime import datetime
from typing import Any


KEY_PREFIX = "vnsk_"


@dataclass(frozen=True)
class ApiKeyRecord:
    id: int
    name: str
    key_prefix: str
    created_at: datetime
    created_by: str
    last_used_at: datetime | None
    revoked_at: datetime | None

    @property
    def active(self) -> bool:
        return self.revoked_at is None


@dataclass(frozen=True)
class CreatedApiKey:
    id: int
    name: str
    key_prefix: str
    secret: str
    created_at: datetime


def hash_secret(secret: str) -> str:
    return hashlib.sha256(secret.encode("utf-8")).hexdigest()


def generate_secret() -> tuple[str, str, str]:
    """Trả (secret đầy đủ, prefix hiển thị, hash). Secret chỉ hiện một lần lúc tạo."""
    raw = secrets.token_urlsafe(32)
    secret = f"{KEY_PREFIX}{raw}"
    prefix = secret[:12]
    return secret, prefix, hash_secret(secret)


def _row(r: dict[str, Any]) -> ApiKeyRecord:
    return ApiKeyRecord(
        id=int(r["id"]),
        name=r["name"],
        key_prefix=r["key_prefix"],
        created_at=r["created_at"],
        created_by=r["created_by"],
        last_used_at=r.get("last_used_at"),
        revoked_at=r.get("revoked_at"),
    )


class ApiKeyService:
    def __init__(self, pool, *, cache_ttl_seconds: float = 30.0) -> None:
        self._pool = pool
        self._cache_ttl = cache_ttl_seconds
        self._by_hash: dict[str, tuple[float, ApiKeyRecord | None]] = {}
        self._any_active: tuple[float, bool] | None = None

    def _cache_get(self, digest: str) -> ApiKeyRecord | None | object:
        hit = self._by_hash.get(digest)
        if hit is None:
            return _MISS
        ts, row = hit
        if time.monotonic() - ts > self._cache_ttl:
            return _MISS
        return row

    def _cache_put(self, digest: str, row: ApiKeyRecord | None) -> None:
        self._by_hash[digest] = (time.monotonic(), row)

    def invalidate(self) -> None:
        self._by_hash.clear()
        self._any_active = None

    async def has_active_keys(self) -> bool:
        now = time.monotonic()
        if self._any_active and now - self._any_active[0] <= self._cache_ttl:
            return self._any_active[1]
        async with self._pool.connection() as conn:
            cur = await conn.execute(
                "SELECT EXISTS (SELECT 1 FROM api_keys WHERE revoked_at IS NULL) AS has_active"
            )
            row = await cur.fetchone()
        active = bool(row["has_active"] if isinstance(row, dict) else row[0])
        self._any_active = (now, active)
        return active

    async def create(self, name: str, *, created_by: str = "cli") -> CreatedApiKey:
        name = name.strip()
        if not name:
            raise ValueError("name không được trống")
        secret, prefix, digest = generate_secret()
        async with self._pool.connection() as conn:
            cur = await conn.execute(
                "INSERT INTO api_keys(name, key_prefix, key_hash, created_by) "
                "VALUES (%s, %s, %s, %s) RETURNING id, created_at",
                (name, prefix, digest, created_by),
            )
            row = await cur.fetchone()
        self.invalidate()
        return CreatedApiKey(
            id=int(row["id"]),
            name=name,
            key_prefix=prefix,
            secret=secret,
            created_at=row["created_at"],
        )

    async def list_keys(self, *, include_revoked: bool = False) -> list[ApiKeyRecord]:
        sql = "SELECT id, name, key_prefix, created_at, created_by, last_used_at, revoked_at FROM api_keys"
        if not include_revoked:
            sql += " WHERE revoked_at IS NULL"
        sql += " ORDER BY created_at DESC, id DESC"
        async with self._pool.connection() as conn:
            cur = await conn.execute(sql)
            rows = await cur.fetchall()
        return [_row(r) for r in rows]

    async def revoke(self, *, key_id: int | None = None, prefix: str | None = None) -> ApiKeyRecord | None:
        if (key_id is None) == (prefix is None):
            raise ValueError("cần đúng một trong key_id hoặc prefix")
        async with self._pool.connection() as conn:
            if key_id is not None:
                cur = await conn.execute(
                    "UPDATE api_keys SET revoked_at = now() "
                    "WHERE id = %s AND revoked_at IS NULL "
                    "RETURNING id, name, key_prefix, created_at, created_by, last_used_at, revoked_at",
                    (key_id,),
                )
            else:
                cur = await conn.execute(
                    "UPDATE api_keys SET revoked_at = now() "
                    "WHERE key_prefix = %s AND revoked_at IS NULL "
                    "RETURNING id, name, key_prefix, created_at, created_by, last_used_at, revoked_at",
                    (prefix,),
                )
            row = await cur.fetchone()
        self.invalidate()
        return _row(row) if row else None

    async def verify(self, secret: str) -> ApiKeyRecord | None:
        if not secret or not secret.startswith(KEY_PREFIX):
            return None
        digest = hash_secret(secret)
        cached = self._cache_get(digest)
        if cached is not _MISS:
            row = cached  # type: ignore[assignment]
            if row is None or not row.active:
                return None
            return row

        async with self._pool.connection() as conn:
            cur = await conn.execute(
                "SELECT id, name, key_prefix, created_at, created_by, last_used_at, revoked_at "
                "FROM api_keys WHERE key_hash = %s",
                (digest,),
            )
            raw = await cur.fetchone()
        if not raw:
            self._cache_put(digest, None)
            return None
        record = _row(raw)
        self._cache_put(digest, record)
        if not record.active:
            return None
        await self._touch(record.id)
        return record

    async def _touch(self, key_id: int) -> None:
        try:
            async with self._pool.connection() as conn:
                await conn.execute(
                    "UPDATE api_keys SET last_used_at = now() WHERE id = %s AND revoked_at IS NULL",
                    (key_id,),
                )
        except Exception:
            pass  # không làm hỏng request xác thực vì lỗi cập nhật last_used


class _MissType:
    pass


_MISS = _MissType()
