"""Middleware xác thực API key và trích xuất credential từ header."""

from __future__ import annotations

from starlette.requests import Request


def extract_api_key(request: Request) -> str | None:
    """Lấy key từ Authorization: Bearer … hoặc X-API-Key."""
    auth = request.headers.get("authorization")
    if auth:
        parts = auth.split(None, 1)
        if len(parts) == 2 and parts[0].lower() == "bearer" and parts[1].strip():
            return parts[1].strip()
    header = request.headers.get("x-api-key")
    if header and header.strip():
        return header.strip()
    return None


def is_mcp_path(path: str) -> bool:
    return path == "/mcp" or path.startswith("/mcp/")
