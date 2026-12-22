"""Check hosted ASGI routing and exercise both SDK paths without a network or database."""

from datetime import UTC, datetime
from unittest.mock import AsyncMock
from uuid import uuid4

import httpx
import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client

from app import auth, db, hosted, quota, scheduling, schemas
from app.agent import memory
from app.agent.client import RemoteTools, local_mcp
from app.agent.turn import Action

TITLE = "Dual Interface Agentic Service (API & MCP, (Domesly))"
URL = "https://service.example"


@pytest.fixture
async def http(monkeypatch):
    monkeypatch.setenv("VERCEL", "1")
    monkeypatch.setenv("VERCEL_PROJECT_PRODUCTION_URL", "service.example")
    monkeypatch.setenv("VERCEL_URL", "preview.example")
    monkeypatch.setenv("DOMESLY_PUBLIC_HOST", "custom.example, previous.example")
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=hosted.app), base_url=URL) as c:
        yield c


async def test_public_links_and_probes(http, monkeypatch):
    monkeypatch.setenv("LLM_PROVIDER", "demo")
    monkeypatch.setattr(auth, "verification_key", Ed25519PrivateKey.generate().public_key)
    monkeypatch.setattr(db, "ready", AsyncMock(return_value=True))
    info = (await http.get("/")).raise_for_status().json()
    assert info["service"] == TITLE
    assert info["mcp"] == "/mcp"
    for url in info["readiness"]:
        assert (await http.get(url)).json() == {"status": "ready"}
        assert (await http.get(url + "/")).json() == {"status": "ready"}
    assert "/agent/openapi.json" in (await http.get(info["agent_docs"])).text
    schema = (await http.get("/agent/openapi.json")).json()
    assert schema["info"]["title"] == TITLE
    assert (await http.get("/openapi.json")).json()["info"]["title"] == TITLE
    assert {"url": "/agent"} in schema["servers"]
    assert "/api/v1/conversations" in schema["paths"]
    assert "/api/v1/appointments" in (await http.get("/openapi.json")).json()["paths"]
    for url in ("/api/v1/appointments", "/mcp", "/agent/api/v1/conversations"):
        assert (await http.post(url)).status_code == 401
    assert local_mcp.get() is None


@pytest.mark.parametrize("pem", ["", "private-invalid-pem"])
async def test_verifier_outage_is_visible_on_all_probes(http, monkeypatch, tmp_path, pem):
    monkeypatch.setattr(auth, "SECRETS", tmp_path)
    monkeypatch.setenv("DOMESLY_VERIFY_PEM", pem)
    monkeypatch.setattr(db, "ready", AsyncMock(return_value=True))
    auth.verification_key.cache_clear()
    for prefix in ("", "/mcp", "/agent"):
        assert (await http.get(prefix + "/health/live")).status_code == 200
        ready = await http.get(prefix + "/health/ready")
        assert ready.status_code == 503 and ready.json() == {"status": "unavailable"}
    url = "/api/v1/workspace"
    assert (await http.get(url)).status_code == 401
    result = await http.get(url, headers={"Authorization": "Bearer test-token"})
    assert result.status_code == 503 and result.json()["error"]["code"] == "unavailable"
    assert "private" not in result.text
    db.ready.assert_not_awaited()


async def test_public_authority_checked_before_rewriting(http):
    for host in ("custom.example", "previous.example", "preview.example", "service.example:443"):
        assert (await http.get("/", headers={"Host": host})).status_code == 200
    for host in ("other.example", "localhost", "mcp:8080", "service.example:8001"):
        response = await http.get(
            "/", headers={"Host": host, "X-Forwarded-Host": "service.example"}
        )
        assert response.status_code == 400
    assert (await http.post("/mcp", headers={"Origin": "https://wrong.example"})).status_code == 403
    assert (await http.post("/mcp", headers={"Origin": URL})).status_code == 401


async def test_hosted_mcp_agent_and_external_sdk_use_same_authenticated_server(http, monkeypatch):
    actor, cid, trace = uuid4(), uuid4(), uuid4()

    def authenticated(headers):
        assert headers["authorization"] == "Bearer test-token"
        return actor, "test-token"

    async def create(user, zone):
        assert user == actor
        async with RemoteTools("test-token", trace, cid) as tools:
            assert (await tools.discover()).keys() == schemas.INPUTS.keys()
            result = await tools.call(Action("find_users", {"query": "Alice"}))
            assert result["data"] == {"users": []}
        return {"id": cid, "timezone": zone, "expires_at": datetime.now(UTC)}

    monkeypatch.setattr(memory, "create", create)
    monkeypatch.setattr(memory, "maintain_memory", AsyncMock())
    monkeypatch.setattr(auth, "authenticate", authenticated)
    monkeypatch.setattr(quota, "admit", AsyncMock(return_value=True))
    execute = AsyncMock(return_value=schemas.Result(ok=True, data={"users": []}))
    monkeypatch.setattr(scheduling, "execute", execute)
    http.headers["Authorization"] = "Bearer test-token"
    async with hosted.app.router.lifespan_context(hosted.app):
        async with (
            streamable_http_client(f"{URL}/mcp", http_client=http) as (read, write, _),
            ClientSession(read, write) as session,
        ):
            assert (await session.initialize()).serverInfo.name == TITLE
            assert {
                tool.name for tool in (await session.list_tools()).tools
            } == schemas.INPUTS.keys()
        result = await http.post("/agent/api/v1/conversations/", json={"timezone": "UTC"})
        assert result.raise_for_status().json()["id"] == str(cid)
    memory.maintain_memory.assert_awaited_once()
    assert local_mcp.get() is None
    assert execute.await_count == 1
    assert (
        execute.await_args.kwargs.items()
        >= {
            "actor_id": actor,
            "correlation_id": trace,
            "conversation_id": cid,
            "source": "mcp",
        }.items()
    )
