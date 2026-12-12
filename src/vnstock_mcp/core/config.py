"""Cấu hình đọc từ biến môi trường."""

from __future__ import annotations

from datetime import date
from functools import lru_cache
from pathlib import Path

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    database_url: str = "postgresql://vnstock_app:vnstock_app@localhost:5432/vnstock"
    migration_database_url: str | None = None
    schema_target: str = "head"
    app_contract: int = 2
    fhsc_concurrency: int = 1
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
    ssi_concurrency: int = 4
    render_concurrency: int = 2

    # Xác thực MCP: khi bật và DB có ít nhất một key còn hiệu lực thì /mcp yêu cầu Bearer hoặc X-API-Key.
    mcp_auth_enabled: bool = True
    mcp_rate_limit_per_minute: int = 60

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

    # Lịch thị trường: ngày nghỉ đột xuất (JSON, ví dụ ["2027-01-04"]), chu kỳ thanh toán và giờ bán được ở T+2
    market_extra_holidays: list[date] = Field(default_factory=list)
    settlement_cycle_days: int = 2
    shares_sellable_time: str = "13:00"

    # Báo giá, sự kiện doanh nghiệp, tổng quan thị trường: TTL cache trong bộ nhớ (giây).
    # `live` áp dụng cho dữ liệu của phiên chưa chốt hoặc đoạn có hôm nay/tương lai; `final` cho phiên đã chốt.
    quote_cache_ttl_live_seconds: int = 30
    quote_cache_ttl_final_seconds: int = 3600
    corporate_actions_ttl_past_seconds: int = 6 * 3600
    corporate_actions_ttl_live_seconds: int = 30 * 60
    market_overview_ttl_final_seconds: int = 24 * 3600
    market_overview_ttl_live_seconds: int = 60

    @property
    def base_url(self) -> str:
        return self.public_base_url.rstrip("/")


@lru_cache
def get_settings() -> Settings:
    return Settings()
