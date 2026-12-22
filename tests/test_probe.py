"""Local contract checks for the unauthenticated hosted probe."""

import httpx
import pytest

from scripts import probe


def site(request: httpx.Request) -> httpx.Response:
    assert request.method == "GET" and "authorization" not in request.headers
    path = request.url.path
    if path == "/":
        if request.headers["Accept"] == "text/html":
            return httpx.Response(307, headers={"Location": "/app/"})
        return httpx.Response(200, json={"app": "/app/", "mcp": "/mcp", "version": "test"})
    if path == "/app/":
        return httpx.Response(
            200,
            headers={"Cache-Control": "no-store"},
            text='src="/app/assets/index-a.js" href="/app/assets/index-b.css"',
        )
    if path.startswith("/app/assets/"):
        mime = "text/javascript" if path.endswith(".js") else "text/css"
        return httpx.Response(200, text="bundle", headers={"content-type": mime})
    if path.endswith("/docs"):
        return httpx.Response(200, text="SwaggerUIBundle")
    if path.endswith("/openapi.json"):
        operation = "conversations" if path.startswith("/agent/") else "workspace"
        return httpx.Response(200, json={"paths": {f"/api/v1/{operation}": {}}})
    if path.endswith("/health/ready"):
        return httpx.Response(200, json={"status": "ready"})
    if path == "/demo/integrations":
        return httpx.Response(200, json=probe.SCENARIO)
    return httpx.Response(401)


def test_public_probe_rechecks_one_cold_start(monkeypatch: pytest.MonkeyPatch) -> None:
    attempts = 0

    def cold(request: httpx.Request) -> httpx.Response:
        nonlocal attempts
        if request.url.path == "/agent/health/ready":
            attempts += 1
            if attempts == 1:
                return httpx.Response(503)
        return site(request)

    monkeypatch.setattr(probe.time, "sleep", lambda _: None)
    with httpx.Client(base_url=probe.PUBLIC, transport=httpx.MockTransport(cold)) as client:
        probe.verify(client, "test")
    assert attempts == 2


@pytest.mark.parametrize(
    "path", ["/app/assets/index-a.js", "/mcp", "/demo/integrations", "/health/ready"]
)
def test_public_probe_checks_actual_content(path: str) -> None:
    def broken(request: httpx.Request) -> httpx.Response:
        if request.url.path == path:
            return httpx.Response(
                200, json={**probe.SCENARIO, "delivered_events": 2, "status": "offline"}
            )
        return site(request)

    with httpx.Client(base_url=probe.PUBLIC, transport=httpx.MockTransport(broken)) as client:
        with pytest.raises(probe.ProbeError, match=path):
            probe.verify(client)
