"""Unit test API key: hash/generate, extract header, middleware auth + rate limit."""

from __future__ import annotations

import contextlib
from types import SimpleNamespace

import httpx
import pytest
from starlette.requests import Request

from vnstock_mcp.api.auth import extract_api_key, is_mcp_path
from vnstock_mcp.app import create_app
from vnstock_mcp.services.api_keys import KEY_PREFIX, generate_secret, hash_secret


def test_generate_secret_is_prefixed_and_hashes_stably():
    secret, prefix, digest = generate_secret()
    assert secret.startswith(KEY_PREFIX)
    assert prefix == secret[:12]
    assert digest == hash_secret(secret)
    assert digest != hash_secret(secret + "x")


def test_extract_api_key_from_bearer_and_header():
    def req(**headers):
        scope = {
            "type": "http",
            "asgi": {"version": "3.0"},
            "http_version": "1.1",
            "method": "GET",
            "path": "/mcp",
            "raw_path": b"/mcp",
            "root_path": "",
            "scheme": "http",
            "query_string": b"",
            "headers": [(k.lower().encode(), v.encode()) for k, v in headers.items()],
            "client": ("127.0.0.1", 123),
            "server": ("test", 80),
        }
        return Request(scope)

    assert extract_api_key(req(Authorization="Bearer sk_test")) == "sk_test"
    assert extract_api_key(req(**{"X-API-Key": "vnsk_abc"})) == "vnsk_abc"
    assert extract_api_key(req(Authorization="Basic x")) is None
    assert extract_api_key(req()) is None
    assert is_mcp_path("/mcp") and is_mcp_path("/mcp/") and not is_mcp_path("/healthz")


class FakeApiKeys:
    def __init__(self, *, active: bool, secret: str | None = None, record_id: int = 1):
        self.active = active
        self.secret = secret
        self.record_id = record_id
        self.verify_calls = 0

    async def has_active_keys(self) -> bool:
        return self.active

    async def verify(self, secret: str):
        self.verify_calls += 1
        if self.secret and secret == self.secret:
            return SimpleNamespace(id=self.record_id, active=True)
        return None


@pytest.fixture
def make_mcp_client(settings):
    @contextlib.asynccontextmanager
    async def factory(*, api_keys=None, auth_enabled=True, rate_limit=60):
        cfg = settings.model_copy(
            update={"mcp_auth_enabled": auth_enabled, "mcp_rate_limit_per_minute": rate_limit}
        )
        services = SimpleNamespace(api_keys=api_keys, settings=cfg)
        app = create_app(cfg, pool=object(), services=services, run_background=False)
        async with app.router.lifespan_context(app):
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
                yield client

    return factory


async def _init(client, headers=None):
    h = {"Accept": "application/json, text/event-stream", "Content-Type": "application/json"}
    if headers:
        h.update(headers)
    body = {
        "jsonrpc": "2.0",
        "id": 1,
        "method": "initialize",
        "params": {
            "protocolVersion": "2025-06-18",
            "capabilities": {},
            "clientInfo": {"name": "t", "version": "0"},
        },
    }
    return await client.post("/mcp", json=body, headers=h)


async def test_mcp_open_when_no_active_keys(make_mcp_client):
    async with make_mcp_client(api_keys=FakeApiKeys(active=False)) as client:
        r = await _init(client)
        assert r.status_code == 200, r.text


async def test_mcp_rejects_missing_key_when_locked(make_mcp_client):
    async with make_mcp_client(api_keys=FakeApiKeys(active=True, secret="vnsk_good")) as client:
        r = await _init(client)
        assert r.status_code == 401
        assert r.json()["error"] == "unauthorized"


async def test_mcp_accepts_bearer_key(make_mcp_client):
    fake = FakeApiKeys(active=True, secret="vnsk_good")
    async with make_mcp_client(api_keys=fake) as client:
        r = await _init(client, headers={"Authorization": "Bearer vnsk_good"})
        assert r.status_code == 200, r.text
        assert fake.verify_calls == 1


async def test_mcp_rate_limit_per_key(make_mcp_client):
    fake = FakeApiKeys(active=True, secret="vnsk_good")
    async with make_mcp_client(api_keys=fake, rate_limit=2) as client:
        headers = {"Authorization": "Bearer vnsk_good"}
        assert (await _init(client, headers=headers)).status_code == 200
        assert (await _init(client, headers=headers)).status_code == 200
        limited = await _init(client, headers=headers)
        assert limited.status_code == 429
        assert limited.headers.get("Retry-After")
        assert limited.json()["error"] == "rate_limited"
