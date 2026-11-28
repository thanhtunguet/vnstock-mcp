"""VNStock MCP server."""

__version__ = "0.1.0"

# Backward-compatible re-exports after package layering refactor.
from vnstock_mcp.api import mcp_server, ratelimit, scheduler
from vnstock_mcp.core import config, errors, normalize, price_models
from vnstock_mcp.infra import cache, db, ssi
from vnstock_mcp.services import (
	charts,
	corporate_actions,
	indicator_service,
	indicators,
	market_calendar,
	market_calendar_data,
	market_overview,
	prices,
	quotes,
	search,
	sync,
)

__all__ = [
	"__version__",
	"cache",
	"charts",
	"config",
	"corporate_actions",
	"db",
	"errors",
	"indicator_service",
	"indicators",
	"market_calendar",
	"market_calendar_data",
	"market_overview",
	"mcp_server",
	"normalize",
	"price_models",
	"prices",
	"quotes",
	"ratelimit",
	"scheduler",
	"search",
	"ssi",
	"sync",
]
