"""Pool kết nối psycopg bất đồng bộ."""

from __future__ import annotations

from psycopg.rows import dict_row
from psycopg_pool import AsyncConnectionPool


def make_pool(database_url: str, *, min_size: int = 1, max_size: int = 10) -> AsyncConnectionPool:
    return AsyncConnectionPool(
        database_url,
        min_size=min_size,
        max_size=max_size,
        open=False,
        kwargs={"row_factory": dict_row, "autocommit": True},
        check=AsyncConnectionPool.check_connection,
    )


# Revision tối thiểu/expand hiện tại. /readyz cũng kiểm tra schema_contract khi bảng đã tồn tại.
SCHEMA_HEAD = "0002"
