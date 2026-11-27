"""Cấu hình đọc từ biến môi trường."""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    database_url: str = "postgresql://vnstock_app:vnstock_app@localhost:5432/vnstock"
    migration_database_url: str | None = None
    public_base_url: str = "http://localhost:8000"
    charts_dir: Path = Path("/data/charts")

    host: str = "0.0.0.0"
    port: int = 8000
    log_level: str = "INFO"

    # DNS rebinding protection của MCP: danh sách Host/Origin được phép. Để trống = tắt kiểm tra.
    mcp_allowed_hosts: list[str] = Field(default_factory=list)
    mcp_allowed_origins: list[str] = Field(default_factory=list)

    # Đồng bộ danh mục
    sync_hour: int = 6
    sync_enabled: bool = True
    sync_min_symbols_per_exchange: int = 50
    sync_min_ratio_vs_previous: float = 0.5

    # Giá lịch sử
    price_cache_ttl_seconds: int = 300
    price_cache_max_entries: int = 256
    max_days_1d: int = 366
    max_days_5m: int = 7
    ssi_concurrency: int = 4
    render_concurrency: int = 2

    # Biểu đồ
    chart_ttl_days: int = 7
    chart_reuse_min_remaining_hours: int = 24
    chart_cleanup_interval_seconds: int = 3600
    chart_rate_limit_per_second: int = 5
    trusted_proxies: list[str] = Field(default_factory=list)

    # Tìm kiếm
    search_candidates: int = 100
    rrf_k: int = 60
    rrf_weight_bm25: float = 1.2
    rrf_weight_fuzzy: float = 1.0
    trgm_word_similarity: float = 0.45
    trgm_similarity: float = 0.3

    @property
    def base_url(self) -> str:
        return self.public_base_url.rstrip("/")


@lru_cache
def get_settings() -> Settings:
    return Settings()
