"""Bảng api_keys cho xác thực MCP (lưu hash, không lưu plaintext).

Revision ID: 0003
Revises: 0002
"""

from __future__ import annotations

import os
import re

from alembic import op

revision = "0003"
down_revision = "0002"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        """
        CREATE TABLE api_keys (
            id            bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
            name          text        NOT NULL,
            key_prefix    text        NOT NULL,
            key_hash      text        NOT NULL,
            created_at    timestamptz NOT NULL DEFAULT now(),
            created_by    text        NOT NULL,
            last_used_at  timestamptz,
            revoked_at    timestamptz,
            UNIQUE (key_hash)
        )
        """
    )
    op.execute(
        "CREATE INDEX api_keys_active_hash_idx ON api_keys (key_hash) WHERE revoked_at IS NULL"
    )
    op.execute("CREATE INDEX api_keys_prefix_idx ON api_keys (key_prefix)")

    role = os.environ.get("APP_DB_ROLE", "vnstock_app")
    if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", role):
        raise RuntimeError("APP_DB_ROLE không hợp lệ")
    op.execute(
        f"""
        DO $$
        BEGIN
            IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = '{role}') THEN
                GRANT SELECT, INSERT, UPDATE, DELETE ON api_keys TO "{role}";
                GRANT USAGE, SELECT ON SEQUENCE api_keys_id_seq TO "{role}";
            END IF;
        END
        $$
        """
    )


def downgrade() -> None:
    op.execute("DROP TABLE IF EXISTS api_keys")
