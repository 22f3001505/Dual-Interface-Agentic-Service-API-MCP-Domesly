"""Verify the sandbox protocol independently of the production client."""

from uuid import uuid4

import httpx
import pytest
from fastapi import FastAPI

from app.integrations import sandbox

AUTH = ("demo-client", "demo-secret")
FORM = {"grant_type": "refresh_token", "refresh_token": "demo-refresh"}
TOKEN = "/oauth/token"
EVENTS = "/v1/calendar/events"


def connect(partner: FastAPI) -> httpx.AsyncClient:
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=partner), base_url="https://mock")


async def refresh(client: httpx.AsyncClient) -> str:
    response = await client.post(TOKEN, auth=AUTH, data=FORM)
    result = response.raise_for_status().json()
    assert result["token_type"] == "Bearer" and result["expires_in"] == 3600
    return f"Bearer {result['access_token']}"


async def test_grant_validation_rotation_and_expiry(monkeypatch: pytest.MonkeyPatch) -> None:
    clock = 0
    monkeypatch.setattr(sandbox, "monotonic", lambda: clock)
    partner = sandbox.create_partner()
    async with connect(partner) as client:
        assert (await client.post(TOKEN, data=FORM)).status_code == 401
        assert (await client.post(TOKEN, auth=AUTH, content="bad")).status_code == 400
        wrong = {**FORM, "refresh_token": "wrong"}
        assert (await client.post(TOKEN, auth=AUTH, data=wrong)).status_code == 400
        assert (await client.post(EVENTS)).status_code == 401
        first, second = await refresh(client), await refresh(client)
        assert first != second and partner.state.refreshes == 2
        client.headers["Authorization"] = first
        assert (await client.post(EVENTS)).status_code == 401
        client.headers["Authorization"] = second
        assert (await client.post(EVENTS)).status_code == 400
        client.headers["Idempotency-Key"] = "invalid"
        assert (await client.post(EVENTS)).status_code == 400
        clock += 3600
        assert (await client.post(EVENTS)).status_code == 401
        assert partner.state.attempts == []


async def test_scripted_outcomes_and_replayed_events() -> None:
    partner = sandbox.create_partner((401, 429, 503, 200, 204))
    key, other, last = (str(uuid4()) for _ in range(3))
    async with connect(partner) as client:
        client.headers.update({"Authorization": await refresh(client), "Idempotency-Key": key})
        assert (await client.post(EVENTS)).status_code == 401
        assert (await client.post(EVENTS)).status_code == 401
        client.headers["Authorization"] = await refresh(client)
        limited = await client.post(EVENTS)
        assert limited.status_code == 429 and limited.headers["retry-after"] == "2"
        assert (await client.post(EVENTS)).status_code == 503
        assert partner.state.delivered == {}
        body = b'{"type": "booked"}'
        for _ in range(2):
            assert (await client.post(EVENTS, content=body)).status_code == 200
        assert (await client.post(EVENTS, content=b"{}")).status_code == 409
        client.headers["Idempotency-Key"] = other
        assert (await client.post(EVENTS, content=body)).status_code == 204
        client.headers["Idempotency-Key"] = last
        assert (await client.post(EVENTS, content=body)).status_code == 200
        assert partner.state.attempts == [key] * 6 + [other, last]
        assert partner.state.delivered == {key: body, other: body, last: body}


def test_bad_script_rejected() -> None:
    with pytest.raises(ValueError):
        sandbox.create_partner((600,))
