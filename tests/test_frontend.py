"""Check the optional browser interface without requiring a production build."""

import httpx
import pytest
from starlette.staticfiles import StaticFiles

from app import frontend, hosted


@pytest.fixture
async def client(monkeypatch, tmp_path):
    monkeypatch.setenv("DOMESLY_PUBLIC_HOST", "schedule.example")
    dist = tmp_path / "dist"
    assets = dist / "assets"
    assets.mkdir(parents=True)
    (dist / "index.html").write_text('<script src="/app/assets/index-ABC.js"></script>')
    (dist / "favicon.svg").write_text("<svg/>")
    (assets / "index-ABC.js").write_text("export default 1")
    (assets / "app.css").write_text("body { color: black }")
    (assets / "index.js.map").write_text("sourcemap")
    private = tmp_path / "private.js"
    private.write_text("unpublished")
    (assets / "outside.js").symlink_to(private)
    monkeypatch.setattr(frontend, "bundle", StaticFiles(directory=dist))
    transport = httpx.ASGITransport(app=hosted.app)
    async with httpx.AsyncClient(transport=transport, base_url="https://schedule.example") as http:
        yield http


async def test_browser_navigation_preserves_service_discovery(client):
    response = await client.get("/", headers={"Accept": "text/html, application/xhtml+xml, */*"})
    assert response.is_redirect and response.headers["location"] == "/app/"
    assert response.headers["vary"] == "Accept"
    for accept in ("*/*", "application/json", "text/html;q=0", "application/json,text/html;q=0.5"):
        index = await client.get("/", headers={"Accept": accept})
        assert index.headers["vary"] == "Accept"
        assert index.json()["app"] == "/app/"
        assert index.json()["api"] == "/api/v1"


async def test_api_only_installation(client, monkeypatch):
    monkeypatch.setattr(frontend, "bundle", None)
    index = await client.get("/", headers={"Accept": "text/html"})
    assert "app" not in index.json() and index.json()["mcp"] == "/mcp"
    assert (await client.get("/app/")).status_code == 404


async def test_browser_bundle_and_cache_policy(client):
    for path in ("/app", "/app/", "/app/index.html"):
        index = (await client.get(path)).raise_for_status()
        assert "/app/assets/index-ABC.js" in index.text
        assert index.headers["content-type"].startswith("text/html")
        assert index.headers["cache-control"] == "no-store"
        assert "etag" not in index.headers and "last-modified" not in index.headers
        assert "default-src 'self'" in index.headers["content-security-policy"]
        assert "style-src 'self' 'unsafe-inline'" in index.headers["content-security-policy"]
    assert (await client.get("/app/favicon.svg")).headers["content-type"] == "image/svg+xml"
    css = await client.head("/app/assets/app.css")
    assert css.status_code == 200 and not css.content
    assert css.headers["content-type"].startswith("text/css")
    js = (await client.get("/app/assets/index-ABC.js")).raise_for_status()
    assert "javascript" in js.headers["content-type"]
    assert js.headers["x-content-type-options"] == "nosniff"
    assert "immutable" in js.headers["cache-control"]
    cached = await client.get(js.url, headers={"If-None-Match": js.headers["etag"]})
    assert cached.status_code == 304


async def test_ui_only_serves_public_files_on_trusted_hosts(client):
    for suffix in ("", "assets/index-ABC.js"):
        url = "/app/" + suffix
        assert (await client.get(url, headers={"Host": "other.example"})).status_code == 400
        assert (await client.post(url)).status_code == 405
    for path in (
        "/app/not-found",
        "/app/assets/nothing.css",
        "/app/assets/outside.js",
        "/app/assets/index.js.map",
        "/app/%2E%2E/private.js",
        "/app/assets/%2e%2e%2f%2e%2e%2fprivate.js",
        "/app/api/v1/appointments",
    ):
        assert (await client.get(path)).status_code == 404
    for path in ("/api/v1/appointments", "/agent/api/v1/conversations", "/mcp"):
        assert (await client.get(path, headers={"Accept": "text/html"})).status_code == 401


async def test_old_cache_validators_cannot_pin_a_previous_release(client):
    legacy = {"If-Modified-Since": "Sat, 01 Jan 2050 00:00:00 GMT"}
    for path in ("/app", "/app/", "/app/index.html"):
        for headers in (legacy, {"If-None-Match": "*"}, {**legacy, "If-None-Match": '"old"'}):
            result = await client.get(path, headers=headers)
            assert result.status_code == 200
            assert "/app/assets/index-ABC.js" in result.text
            assert result.headers["cache-control"] == "no-store"
