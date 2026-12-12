"""CLI: serve | migrate | sync-symbols | cleanup-charts | flags | keys."""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
import sys

from vnstock_mcp.core.config import get_settings
from vnstock_mcp.infra.db import make_pool


def _setup_logging(level: str) -> None:
    logging.basicConfig(level=level.upper(), format="%(asctime)s %(levelname)s %(name)s: %(message)s")


async def _with_pool(fn):
    pool = make_pool(get_settings().database_url, max_size=4)
    await pool.open(wait=True, timeout=30)
    try:
        return await fn(pool)
    finally:
        await pool.close()


def _sync_symbols() -> int:
    from vnstock_mcp.services.sync import SyncService

    async def run(pool):
        return await SyncService(pool, get_settings()).run()

    result = asyncio.run(_with_pool(run))
    print(json.dumps(result.__dict__, ensure_ascii=False, default=str))
    return {"success": 0, "failed": 1, "skipped": 3}[result.status]


def _cleanup_charts() -> int:
    from vnstock_mcp.services.charts import ChartStore

    async def run(pool):
        return await ChartStore(pool, get_settings()).cleanup()

    print(json.dumps(asyncio.run(_with_pool(run))))
    return 0


def _flags(args: argparse.Namespace) -> int:
    async def run(pool):
        async with pool.connection() as conn:
            if args.action == "set":
                try:
                    value = json.loads(args.value)
                except json.JSONDecodeError:
                    value = args.value  # chuỗi trơn, ví dụ: dual
                await conn.execute(
                    "INSERT INTO feature_flags(key, value, updated_by) VALUES (%s, %s::jsonb, %s) "
                    "ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value, updated_at = now(), updated_by = EXCLUDED.updated_by",
                    (args.key, json.dumps(value), args.by),
                )
            cur = await conn.execute("SELECT key, value, updated_at, updated_by FROM feature_flags ORDER BY key")
            return await cur.fetchall()

    print(json.dumps(asyncio.run(_with_pool(run)), ensure_ascii=False, default=str, indent=2))
    return 0


def _keys(args: argparse.Namespace) -> int:
    from vnstock_mcp.services.api_keys import ApiKeyService

    async def run(pool):
        svc = ApiKeyService(pool)
        if args.action == "create":
            created = await svc.create(args.name, created_by=args.by)
            return {
                "id": created.id,
                "name": created.name,
                "key_prefix": created.key_prefix,
                "secret": created.secret,
                "created_at": created.created_at,
                "note": "Lưu secret ngay — chỉ hiện một lần.",
            }
        if args.action == "revoke":
            key_id = int(args.identifier) if args.identifier.isdigit() else None
            prefix = None if key_id is not None else args.identifier
            revoked = await svc.revoke(key_id=key_id, prefix=prefix)
            if revoked is None:
                return {"error": "not_found", "identifier": args.identifier}
            return {
                "id": revoked.id,
                "name": revoked.name,
                "key_prefix": revoked.key_prefix,
                "revoked_at": revoked.revoked_at,
            }
        rows = await svc.list_keys(include_revoked=args.all)
        return [
            {
                "id": r.id,
                "name": r.name,
                "key_prefix": r.key_prefix,
                "created_at": r.created_at,
                "created_by": r.created_by,
                "last_used_at": r.last_used_at,
                "revoked_at": r.revoked_at,
                "active": r.active,
            }
            for r in rows
        ]

    print(json.dumps(asyncio.run(_with_pool(run)), ensure_ascii=False, default=str, indent=2))
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="vnstock-mcp")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("serve", help="Chạy FastAPI (MCP + SVG)")
    migrate_parser = sub.add_parser("migrate", help="Chạy Alembic migration bằng MIGRATION_DATABASE_URL")
    migrate_parser.add_argument("--to", dest="target", default="head", help="Revision đích, ví dụ 0003")
    sub.add_parser("sync-symbols", help="Đồng bộ danh mục chứng khoán một lần")
    sub.add_parser("cleanup-charts", help="Dọn biểu đồ hết hạn và file mồ côi")
    flags_parser = sub.add_parser("flags", help="Xem hoặc đặt feature flag trong DB")
    flags_parser.add_argument("action", choices=["list", "set"])
    flags_parser.add_argument("key", nargs="?")
    flags_parser.add_argument("value", nargs="?", help="JSON hoặc chuỗi, ví dụ: true, 50, dual")
    flags_parser.add_argument("--by", default="cli", help="Ghi vào updated_by")
    keys_parser = sub.add_parser("keys", help="Tạo / liệt kê / thu hồi API key cho /mcp")
    keys_sub = keys_parser.add_subparsers(dest="action", required=True)
    create_key = keys_sub.add_parser("create", help="Tạo key mới (in secret một lần)")
    create_key.add_argument("--name", required=True, help="Tên gợi nhớ, ví dụ: cursor-local")
    create_key.add_argument("--by", default="cli", help="Ghi vào created_by")
    list_keys = keys_sub.add_parser("list", help="Liệt kê key (không hiện secret)")
    list_keys.add_argument("--all", action="store_true", help="Gồm cả key đã thu hồi")
    revoke_key = keys_sub.add_parser("revoke", help="Thu hồi theo id hoặc key_prefix")
    revoke_key.add_argument("identifier", help="id số hoặc key_prefix, ví dụ: 3 hoặc vnsk_AbCdEf")
    args = parser.parse_args(argv)
    if args.command == "flags" and args.action == "set" and (args.key is None or args.value is None):
        parser.error("flags set cần <key> và <value>")
    settings = get_settings()
    _setup_logging(settings.log_level)

    if args.command == "serve":
        import uvicorn

        uvicorn.run(
            "vnstock_mcp.app:create_app", factory=True, host=settings.host, port=settings.port,
            workers=1, proxy_headers=False, log_level=settings.log_level.lower(),
        )
        return 0
    if args.command == "migrate":
        from .migrate import upgrade_to_target

        upgrade_to_target(target=args.target)
        return 0
    if args.command == "flags":
        return _flags(args)
    if args.command == "keys":
        return _keys(args)
    if args.command == "sync-symbols":
        return _sync_symbols()
    return _cleanup_charts()


if __name__ == "__main__":
    sys.exit(main())
