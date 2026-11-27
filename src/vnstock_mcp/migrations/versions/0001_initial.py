"""Danh mục chứng khoán, nhật ký đồng bộ, metadata biểu đồ và chỉ mục tìm kiếm.

Revision ID: 0001
Revises:
"""
import os
import re

from alembic import op

revision = "0001"
down_revision = None
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("CREATE EXTENSION IF NOT EXISTS pg_textsearch")
    op.execute("CREATE EXTENSION IF NOT EXISTS pg_trgm")

    op.execute(
        """
        CREATE TABLE securities (
            exchange        text        NOT NULL,
            symbol          text        NOT NULL,
            name_vi         text        NOT NULL DEFAULT '',
            name_en         text        NOT NULL DEFAULT '',
            instrument_type text        NOT NULL,
            is_active       boolean     NOT NULL DEFAULT true,
            last_seen_at    timestamptz NOT NULL,
            symbol_norm     text        NOT NULL,
            name_vi_norm    text        NOT NULL DEFAULT '',
            name_en_norm    text        NOT NULL DEFAULT '',
            search_text_norm text       NOT NULL,
            PRIMARY KEY (exchange, symbol),
            CHECK (exchange IN ('HOSE', 'HNX', 'UPCOM'))
        )
        """
    )
    # Khớp chính xác và tiền tố trên mã chuẩn hóa.
    op.execute("CREATE INDEX securities_symbol_norm_idx ON securities (symbol_norm text_pattern_ops)")
    # BM25 (pg_textsearch) trên mã + tên Việt/Anh đã bỏ dấu.
    op.execute(
        "CREATE INDEX securities_search_bm25_idx ON securities USING bm25 (search_text_norm) "
        "WITH (text_config='simple')"
    )
    # Fuzzy (pg_trgm).
    op.execute("CREATE INDEX securities_symbol_trgm_idx ON securities USING gin (symbol_norm gin_trgm_ops)")
    op.execute("CREATE INDEX securities_name_vi_trgm_idx ON securities USING gin (name_vi_norm gin_trgm_ops)")
    op.execute("CREATE INDEX securities_name_en_trgm_idx ON securities USING gin (name_en_norm gin_trgm_ops)")

    op.execute(
        """
        CREATE TABLE sync_runs (
            id            bigserial   PRIMARY KEY,
            started_at    timestamptz NOT NULL DEFAULT now(),
            finished_at   timestamptz,
            status        text        NOT NULL CHECK (status IN ('running', 'success', 'failed')),
            counts        jsonb       NOT NULL DEFAULT '{}'::jsonb,
            error_code    text,
            error_message text
        )
        """
    )
    op.execute("CREATE INDEX sync_runs_status_finished_idx ON sync_runs (status, finished_at DESC)")

    op.execute(
        """
        CREATE TABLE charts (
            chart_id    text        PRIMARY KEY,
            cache_key   text        NOT NULL,
            created_at  timestamptz NOT NULL DEFAULT now(),
            expires_at  timestamptz NOT NULL,
            data_as_of  timestamptz NOT NULL,
            bar_count   integer     NOT NULL,
            etag        text        NOT NULL
        )
        """
    )
    op.execute("CREATE INDEX charts_cache_key_idx ON charts (cache_key, expires_at DESC)")
    op.execute("CREATE INDEX charts_expires_idx ON charts (expires_at)")

    # Role ứng dụng (nếu tồn tại) chỉ cần đọc/ghi dữ liệu.
    role = os.environ.get("APP_DB_ROLE", "vnstock_app")
    if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", role):
        raise RuntimeError("APP_DB_ROLE không hợp lệ")
    op.execute(
        f"""
        DO $$
        BEGIN
            IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = '{role}') THEN
                GRANT SELECT, INSERT, UPDATE, DELETE ON securities, sync_runs, charts TO "{role}";
                GRANT USAGE, SELECT ON SEQUENCE sync_runs_id_seq TO "{role}";
                GRANT SELECT ON alembic_version TO "{role}";
            END IF;
        END
        $$
        """
    )


def downgrade() -> None:
    op.execute("DROP TABLE IF EXISTS charts")
    op.execute("DROP TABLE IF EXISTS sync_runs")
    op.execute("DROP TABLE IF EXISTS securities")
