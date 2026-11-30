"""Expand schema for multiple markets, venues, sources and instruments.

Revision ID: 0002
Revises: 0001
"""

from __future__ import annotations

import os
import re

from alembic import op

revision = "0002"
down_revision = "0001"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("CREATE EXTENSION IF NOT EXISTS pg_textsearch")
    op.execute("CREATE EXTENSION IF NOT EXISTS pg_trgm")

    op.execute("""
        CREATE TABLE markets (
            code text PRIMARY KEY,
            name_vi text NOT NULL,
            name_en text NOT NULL,
            timezone text NOT NULL,
            currency text NOT NULL
        )
    """)
    op.execute("""
        CREATE TABLE venues (
            market text NOT NULL REFERENCES markets(code),
            code text NOT NULL,
            name text NOT NULL DEFAULT '',
            PRIMARY KEY (market, code)
        )
    """)
    op.execute("""
        CREATE TABLE sources (
            code text PRIMARY KEY,
            name text NOT NULL
        )
    """)

    op.execute("""
        INSERT INTO markets(code, name_vi, name_en, timezone, currency) VALUES
            ('vn_equity', 'Chứng khoán Việt Nam', 'Vietnam equity', 'Asia/Ho_Chi_Minh', 'VND'),
            ('global_commodity', 'Hàng hóa toàn cầu', 'Global commodity', 'America/New_York', 'USD')
        ON CONFLICT (code) DO NOTHING
    """)
    op.execute("""
        INSERT INTO venues(market, code, name) VALUES
            ('vn_equity', 'HOSE', 'HOSE'),
            ('vn_equity', 'HNX', 'HNX'),
            ('vn_equity', 'UPCOM', 'UPCoM'),
            ('global_commodity', 'OTC', 'OTC')
        ON CONFLICT (market, code) DO NOTHING
    """)
    op.execute("""
        INSERT INTO sources(code, name) VALUES
            ('ssi', 'SSI FastConnect'),
            ('fhsc', 'FHSC Open API')
        ON CONFLICT (code) DO NOTHING
    """)

    op.execute("""
        CREATE TABLE instruments (
            id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
            market text NOT NULL,
            venue text NOT NULL,
            symbol text NOT NULL,
            name_vi text NOT NULL DEFAULT '',
            name_en text NOT NULL DEFAULT '',
            instrument_type text NOT NULL,
            quote_currency text NOT NULL,
            is_active boolean NOT NULL DEFAULT true,
            first_seen_at timestamptz NOT NULL DEFAULT now(),
            last_seen_at timestamptz NOT NULL,
            symbol_norm text NOT NULL,
            name_vi_norm text NOT NULL DEFAULT '',
            name_en_norm text NOT NULL DEFAULT '',
            search_text_norm text NOT NULL,
            UNIQUE (market, venue, symbol),
            FOREIGN KEY (market, venue) REFERENCES venues (market, code)
        )
    """)
    op.execute("CREATE INDEX instruments_symbol_norm_idx ON instruments (symbol_norm text_pattern_ops)")
    op.execute("CREATE INDEX instruments_market_venue_idx ON instruments (market, venue)")
    op.execute("CREATE INDEX instruments_search_bm25_idx ON instruments USING bm25 (search_text_norm) WITH (text_config='simple')")
    op.execute("CREATE INDEX instruments_symbol_trgm_idx ON instruments USING gin (symbol_norm gin_trgm_ops)")
    op.execute("CREATE INDEX instruments_name_vi_trgm_idx ON instruments USING gin (name_vi_norm gin_trgm_ops)")
    op.execute("CREATE INDEX instruments_name_en_trgm_idx ON instruments USING gin (name_en_norm gin_trgm_ops)")

    op.execute("""
        CREATE TABLE instrument_sources (
            instrument_id bigint NOT NULL REFERENCES instruments(id),
            source text NOT NULL REFERENCES sources(code),
            source_symbol text NOT NULL,
            source_venue text NOT NULL DEFAULT '',
            source_type text,
            is_active boolean NOT NULL DEFAULT true,
            last_seen_at timestamptz NOT NULL,
            PRIMARY KEY (instrument_id, source),
            UNIQUE (source, source_venue, source_symbol)
        )
    """)

    op.execute("""
        CREATE TABLE schema_contract (
            id boolean PRIMARY KEY DEFAULT true CHECK (id),
            min_app_contract int NOT NULL,
            max_app_contract int NOT NULL
        )
    """)
    op.execute("INSERT INTO schema_contract(id, min_app_contract, max_app_contract) VALUES (true, 1, 2)")

    op.execute("""
        CREATE TABLE feature_flags (
            key text PRIMARY KEY,
            value jsonb NOT NULL,
            updated_at timestamptz NOT NULL DEFAULT now(),
            updated_by text NOT NULL
        )
    """)
    op.execute("""
        INSERT INTO feature_flags(key, value, updated_by) VALUES
            ('catalog_write_mode', '"legacy"'::jsonb, 'migration'),
            ('catalog_read_mode', '"legacy"'::jsonb, 'migration'),
            ('catalog_read_new_percent', '0'::jsonb, 'migration'),
            ('market.vn_equity.enabled', 'true'::jsonb, 'migration'),
            ('market.global_commodity.enabled', 'false'::jsonb, 'migration')
    """)

    op.execute("""
        CREATE TABLE app_instances (
            instance_id text PRIMARY KEY,
            app_version text NOT NULL,
            app_contract int NOT NULL,
            started_at timestamptz NOT NULL,
            heartbeat_at timestamptz NOT NULL
        )
    """)
    op.execute("""
        CREATE TABLE backfill_jobs (
            name text PRIMARY KEY,
            cursor jsonb,
            status text NOT NULL,
            rows_done bigint NOT NULL DEFAULT 0,
            started_at timestamptz,
            updated_at timestamptz,
            finished_at timestamptz
        )
    """)

    op.execute("ALTER TABLE sync_runs ADD COLUMN source text DEFAULT 'ssi', ADD COLUMN market text DEFAULT 'vn_equity'")

    role = os.environ.get("APP_DB_ROLE", "vnstock_app")
    if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", role):
        raise RuntimeError("APP_DB_ROLE không hợp lệ")
    op.execute(f"""
        DO $$
        BEGIN
            IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = '{role}') THEN
                GRANT SELECT, INSERT, UPDATE, DELETE ON
                    markets, venues, sources, instruments, instrument_sources,
                    schema_contract, feature_flags, app_instances, backfill_jobs TO "{role}";
                GRANT USAGE, SELECT ON SEQUENCE instruments_id_seq TO "{role}";
            END IF;
        END
        $$
    """)


def downgrade() -> None:
    op.execute("ALTER TABLE sync_runs DROP COLUMN IF EXISTS source")
    op.execute("ALTER TABLE sync_runs DROP COLUMN IF EXISTS market")
    op.execute("DROP TABLE IF EXISTS backfill_jobs")
    op.execute("DROP TABLE IF EXISTS app_instances")
    op.execute("DROP TABLE IF EXISTS feature_flags")
    op.execute("DROP TABLE IF EXISTS schema_contract")
    op.execute("DROP TABLE IF EXISTS instrument_sources")
    op.execute("DROP TABLE IF EXISTS instruments")
    op.execute("DROP TABLE IF EXISTS sources")
    op.execute("DROP TABLE IF EXISTS venues")
    op.execute("DROP TABLE IF EXISTS markets")
