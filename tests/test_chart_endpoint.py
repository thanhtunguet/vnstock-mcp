import contextlib
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import httpx
import pytest

from vnstock_mcp.app import create_app

CID = "a" * 32
PNG_CID = "c" * 32
ETAG = '"deadbeef"'
SVG = b'<svg xmlns="http://www.w3.org/2000/svg"/>'
PNG = b"\x89PNG\r\n\x1a\nfake"


class FakeStore:
    def __init__(self, tmp_path, expires_in=timedelta(days=7)):
        self.rows = {CID: {"etag": ETAG, "expires_at": datetime.now(timezone.utc) + expires_in, "created_at": datetime.now(timezone.utc)}}
        self.dir = tmp_path
        (tmp_path / f"{CID}.svg").write_bytes(SVG)
        (tmp_path / f"{PNG_CID}.png").write_bytes(PNG)
        self.rows[PNG_CID] = dict(self.rows[CID])
        self.lookups = 0

    async def lookup(self, chart_id):
        self.lookups += 1
        return self.rows.get(chart_id)

    def path(self, chart_id, image_format="svg"):
        return self.dir / f"{chart_id}.{image_format}"


@pytest.fixture
def make_client(settings, tmp_path):
    # Lifespan (task group của MCP) phải mở và đóng trong cùng một task nên không đặt trong fixture async.
    @contextlib.asynccontextmanager
    async def factory():
        store = FakeStore(tmp_path)
        app = create_app(settings, pool=object(), services=SimpleNamespace(charts=store), run_background=False)
        async with app.router.lifespan_context(app):
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as c:
                c.store = store
                yield c

    return factory


async def test_serves_svg_with_headers(make_client):
    async with make_client() as client:
        r = await client.get(f"/charts/{CID}.svg")
        assert r.status_code == 200
        assert r.headers["content-type"] == "image/svg+xml"
        assert r.headers["etag"] == ETAG
        cc = r.headers["cache-control"]
        assert cc.startswith("private, max-age=") and 0 < int(cc.split("=")[1]) <= 7 * 86400
        assert r.headers["x-content-type-options"] == "nosniff"
        assert "sandbox" in r.headers["content-security-policy"]
        assert r.content == SVG


async def test_serves_png_with_png_content_type(make_client):
    async with make_client() as client:
        r = await client.get(f"/charts/{PNG_CID}.png")
        assert r.status_code == 200
        assert r.headers["content-type"] == "image/png"
        assert r.headers["x-content-type-options"] == "nosniff"
        assert r.content == PNG
        assert (await client.get(f"/charts/{PNG_CID}.png", headers={"If-None-Match": ETAG})).status_code == 304


async def test_wrong_extension_for_existing_chart_is_404_even_with_etag(make_client):
    async with make_client() as client:
        for path in (f"/charts/{CID}.png", f"/charts/{PNG_CID}.svg"):
            assert (await client.get(path)).status_code == 404
            assert (await client.get(path, headers={"If-None-Match": ETAG})).status_code == 404


async def test_conditional_request_returns_304_without_body(make_client):
    async with make_client() as client:
        r = await client.get(f"/charts/{CID}.svg", headers={"If-None-Match": ETAG})
        assert r.status_code == 304 and r.content == b"" and r.headers["etag"] == ETAG
        r = await client.get(f"/charts/{CID}.svg", headers={"If-None-Match": '"other"'})
        assert r.status_code == 200


async def test_max_age_is_capped_by_remaining_lifetime(make_client):
    async with make_client() as client:
        client.store.rows[CID]["expires_at"] = datetime.now(timezone.utc) + timedelta(seconds=90)
        r = await client.get(f"/charts/{CID}.svg")
        assert 0 < int(r.headers["cache-control"].split("=")[1]) <= 90


@pytest.mark.parametrize("path", ["/charts/unknown.svg", f"/charts/{'b' * 32}.svg", "/charts/..%2f..%2fetc%2fpasswd.svg", f"/charts/{CID.upper()}.svg", "/charts/unknown.png", f"/charts/{'b' * 32}.png", "/charts/x.gif"])
async def test_unknown_or_malformed_ids_are_404(make_client, path):
    async with make_client() as client:
        assert (await client.get(path)).status_code == 404


async def test_expired_chart_is_404_even_if_file_exists(make_client):
    async with make_client() as client:
        client.store.rows[CID]["expires_at"] = datetime.now(timezone.utc) - timedelta(seconds=1)
        assert (await client.get(f"/charts/{CID}.svg")).status_code == 404


async def test_missing_file_is_404(make_client):
    async with make_client() as client:
        client.store.path(CID).unlink()
        assert (await client.get(f"/charts/{CID}.svg")).status_code == 404


async def test_rate_limit_counts_conditional_requests_and_sets_retry_after(make_client):
    async with make_client() as client:
        codes = []
        for i in range(7):
            r = await client.get(f"/charts/{CID}.svg", headers={"If-None-Match": ETAG} if i % 2 else {})
            codes.append(r.status_code)
        assert codes[:5] == [200, 304, 200, 304, 200]
        assert codes[5:] == [429, 429]
        assert int(r.headers["retry-after"]) >= 1
        assert client.store.lookups == 5  # request bị chặn không chạm tới DB


async def test_healthz(make_client):
    async with make_client() as client:
        r = await client.get("/healthz")
        assert r.status_code == 200 and r.json() == {"status": "ok"}
