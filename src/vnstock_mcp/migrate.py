"""Chạy Alembic bằng role migration."""

from __future__ import annotations

from pathlib import Path

from alembic import command
from alembic.config import Config

from vnstock_mcp.core.config import get_settings


def alembic_config(url: str | None = None) -> Config:
    cfg = Config()
    cfg.set_main_option("script_location", str(Path(__file__).parent / "migrations"))
    cfg.set_main_option("path_separator", "os")
    if url:
        cfg.set_main_option("sqlalchemy.url", url.replace("%", "%%"))
    return cfg


def upgrade_to_target(url: str | None = None, target: str = "head") -> None:
    settings = get_settings()
    command.upgrade(alembic_config(url or settings.migration_database_url or settings.database_url), target)


def upgrade_to_head(url: str | None = None) -> None:
    upgrade_to_target(url=url, target="head")
