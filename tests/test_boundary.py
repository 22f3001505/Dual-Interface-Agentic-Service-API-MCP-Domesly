import time
from uuid import uuid4

import httpx
import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat
from starlette.datastructures import Headers

from app import api, auth
from app.identity import AUDIENCE, ISSUER, USERS


def test_token_claims_and_signature(monkeypatch):
    key = Ed25519PrivateKey.generate()
    public = key.public_key().public_bytes(Encoding.PEM, PublicFormat.SubjectPublicKeyInfo)
    monkeypatch.setattr(auth, "verification_key", lambda: public)
    base = {
        "sub": str(USERS["Alice"]),
        "iss": ISSUER,
        "aud": AUDIENCE,
        "exp": int(time.time()) + 300,
        "iat": int(time.time()),
    }

    def signed(claims, issuer_key=key):
        return ("authorization", "Bearer " + jwt.encode(claims, issuer_key, algorithm="EdDSA"))

    token = signed(base)
    assert auth.authenticate(Headers(dict([token])))[0] == USERS["Alice"]
    for bad in [
        signed({**base, "exp": 1}),
        signed({**base, "sub": str(uuid4())}),
        signed({**base, "iss": "other"}),
        signed({**base, "aud": "other"}),
        signed(base, Ed25519PrivateKey.generate()),
        ("authorization", "Bearer invalid"),
        ("authorization", "Basic test"),
    ]:
        with pytest.raises((ValueError, jwt.InvalidTokenError)):
            auth.authenticate(Headers(dict([bad])))
    with pytest.raises(ValueError):
        auth.authenticate(Headers(raw=[(b"authorization", token[1].encode())] * 2))


async def test_chunked_and_trace_boundaries(monkeypatch, capsys):
    monkeypatch.setattr(auth, "authenticate", lambda _: (uuid4(), "token-not-for-logs"))

    async def chunks():
        for _ in range(3):
            yield b"x" * 32000

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=api.app), base_url="http://testserver"
    ) as client:
        assert (await client.post("/api/v1/appointments", content=chunks())).status_code == 413
        assert (
            await client.get("/api/v1/users", headers={"X-Correlation-ID": "bad"})
        ).status_code == 422
        trace = str(uuid4())
        result = await client.get("/api/v1/users", headers={"X-Correlation-ID": trace})
        assert result.headers["X-Correlation-ID"] == trace
        assert result.headers["X-Request-ID"] != trace
        assert result.headers["Cache-Control"] == "no-store"
        assert (await client.get("http://other/health/ready")).status_code == 400
    assert "token-not-for-logs" not in capsys.readouterr().out


def test_per_actor_rate_limit():
    boundary = auth.Boundary(api.app, "agent")
    actor = uuid4()
    for _ in range(60):
        assert not boundary.throttled(actor, 0)
    assert boundary.throttled(actor, 50)
    assert not boundary.throttled(uuid4(), 50)
    assert not boundary.throttled(actor, 61)


@pytest.mark.parametrize(
    "scenario,expected",
    [
        ("demo", 200),
        ("live_ok", 200),
        ("missing_token", 503),
        ("unknown_model", 503),
        ("unreachable", 503),
        ("unauthorized", 503),
    ],
)
async def test_agent_readiness_checks_live_model_catalog(monkeypatch, scenario, expected):
    from unittest.mock import AsyncMock

    from app import web
    from app.agent.main import app

    monkeypatch.setattr(web.db, "ready", AsyncMock(return_value=True))
    monkeypatch.setattr(web, "mcp_ready", AsyncMock(return_value=True))
    monkeypatch.setenv("LLM_PROVIDER", "demo" if scenario == "demo" else "live")
    monkeypatch.setenv("LLM_BASE_URL", "http://local-model.test/v1")
    monkeypatch.setenv("LLM_MODEL", "fixture-model")
    monkeypatch.setenv("LLM_API_KEY", "" if scenario == "missing_token" else "fixture-secret")
    calls = []
    send = httpx.AsyncClient.send

    async def model_catalog(self, request, **kwargs):
        if request.url.host != "local-model.test":
            return await send(self, request, **kwargs)
        assert request.method == "GET" and request.url.path == "/v1/models"
        assert request.headers["authorization"] == "Bearer fixture-secret"
        calls.append(request.url.path)
        if scenario == "unreachable":
            raise httpx.ConnectError("connection failed", request=request)
        return httpx.Response(
            401 if scenario == "unauthorized" else 200,
            json={"data": [{"id": "other" if scenario == "unknown_model" else "fixture-model"}]},
            request=request,
        )

    monkeypatch.setattr(httpx.AsyncClient, "send", model_catalog)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://testserver"
    ) as client:
        assert (await client.get("/health/live")).status_code == 200
        result = await client.get("/health/ready")
        assert result.status_code == expected
        assert "fixture" not in result.text
    assert len(calls) == (0 if scenario in {"demo", "missing_token"} else 1)
