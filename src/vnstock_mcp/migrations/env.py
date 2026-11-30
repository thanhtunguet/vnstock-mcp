from __future__ import annotations

import os

from alembic import context
from sqlalchemy import create_engine, pool, text


def _url() -> str:
    url = context.config.get_main_option("sqlalchemy.url") or os.environ.get("MIGRATION_DATABASE_URL") or os.environ["DATABASE_URL"]
    if url.startswith("postgresql://"):
        url = "postgresql+psycopg://" + url[len("postgresql://") :]
    return url


def run_migrations_online() -> None:
    engine = create_engine(_url(), poolclass=pool.NullPool)
    with engine.connect() as connection:
        # Lấy khóa trước khi đặt lock_timeout: lock_timeout cũng áp dụng cho advisory lock nên sẽ làm bản migrate
        # thứ hai thất bại thay vì chờ. Các lệnh này autobegin một transaction; phải commit để Alembic tự quản lý
        # transaction của từng migration (nếu không, DDL và alembic_version bị rollback khi đóng kết nối).
        connection.execute(text("SELECT pg_advisory_lock(hashtext('vnstock_mcp_migrations'))"))
        connection.execute(text("SET lock_timeout = '3s'"))
        connection.execute(text("SET statement_timeout = '60s'"))
        connection.commit()
        try:
            context.configure(
                connection=connection,
                target_metadata=None,
                transaction_per_migration=True,
            )
            with context.begin_transaction():
                context.run_migrations()
        finally:
            connection.rollback()  # bỏ transaction hỏng (nếu có) để lệnh nhả khóa chạy được
            connection.execute(text("SELECT pg_advisory_unlock(hashtext('vnstock_mcp_migrations'))"))
            connection.commit()


run_migrations_online()
