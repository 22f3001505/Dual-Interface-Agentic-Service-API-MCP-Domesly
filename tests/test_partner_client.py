"""Exercise the partner HTTP boundary, including concurrency and error sanitization."""

import asyncio
from email.utils import formatdate
from urllib.parse import parse_qs
from uuid import uuid4

import httpx
import pytest

from app.integrations import client
from app.integrations.client import DeliveryError, PartnerClient

GRANT = {"token_type": "Bearer", "access_token": "test", "expires_in": 3600}
PAYLOAD = b'{"version":1}'


def partner(http):
    return PartnerClient(http, client_id="id", client_secret="secret", refresh_token="grant")


def connect(handler):
    return httpx.AsyncClient(
        base_url="https://partner.test",
        transport=httpx.MockTransport(handler),
        follow_redirects=True,
    )


async def test_parallel_rejections_share_one_refresh_and_replay_exact_requests(monkeypatch):
    clock = 10.0
    monkeypatch.setattr(client, "monotonic", lambda: clock)
    grants = 0
    calls = []
    barrier = asyncio.Barrier(2)

    async def respond(request):
        nonlocal grants
        assert request.method == "POST"
        if request.url.path == "/oauth/token":
            assert request.headers["authorization"] == "Basic aWQ6c2VjcmV0"
            assert parse_qs(request.content.decode()) == {
                "grant_type": ["refresh_token"],
                "refresh_token": ["grant"],
            }
            grants += 1
            await asyncio.sleep(0)
            return httpx.Response(200, json={**GRANT, "access_token": f"test-{grants}"})
        assert request.url.path == "/v1/calendar/events"
        assert request.content == PAYLOAD
        assert request.headers["content-type"] == "application/json"
        calls.append(request.headers["idempotency-key"])
        bearer = request.headers["authorization"]
        if bearer == "Bearer test-1":
            await asyncio.wait_for(barrier.wait(), timeout=1)
            return httpx.Response(401)
        assert bearer == f"Bearer test-{grants}"
        return httpx.Response(204)

    ids = [uuid4(), uuid4()]
    async with connect(respond) as http:
        relay = partner(http)
        await asyncio.gather(*(relay.deliver(key, PAYLOAD) for key in ids))
        assert grants == 2
        assert sorted(calls) == sorted(str(key) for key in ids * 2)
        await relay.deliver(uuid4(), PAYLOAD)
        assert grants == 2
        clock += 3600
        await relay.deliver(uuid4(), PAYLOAD)
        assert grants == 3


@pytest.mark.parametrize(
    "status,header,code,retryable,delay",
    [
        (401, "", "unauthorized", False, 0),
        (403, "", "rejected", False, 0),
        (307, "", "rejected", False, 0),
        (429, " 0012 ", "rate_limited", True, 12),
        (429, "9" * 5000, "rate_limited", False, 0),
        (408, "invalid", "upstream_unavailable", True, 0),
        (502, "0", "upstream_unavailable", True, 0),
        (503, formatdate(100, usegmt=True), "upstream_unavailable", True, 6),
        (503, formatdate(1, usegmt=True), "upstream_unavailable", True, 0),
    ],
)
async def test_retry_policy_and_one_replay_limit(
    monkeypatch, status, header, code, retryable, delay
):
    monkeypatch.setattr(client, "time", lambda: 94.5)
    requests = []

    def respond(request):
        assert request.url.host == "partner.test"
        requests.append(request.url.path)
        if request.url.path == "/oauth/token":
            return httpx.Response(200, json=GRANT)
        return httpx.Response(
            status,
            text="private partner details",
            headers={"Retry-After": header, "Location": "https://other.test"},
        )

    async with connect(respond) as http:
        with pytest.raises(DeliveryError) as caught:
            await partner(http).deliver(uuid4(), PAYLOAD)
    error = caught.value
    assert (error.code, error.retryable, error.retry_after) == (code, retryable, delay)
    assert str(error) == code
    assert requests == ["/oauth/token", "/v1/calendar/events"] * (2 if status == 401 else 1)


@pytest.mark.parametrize(
    "reply,code,retryable",
    [
        (httpx.Response(400, text="private details"), "token_rejected", False),
        (httpx.Response(429), "rate_limited", True),
        (httpx.Response(200, text="not JSON"), "invalid_token_response", False),
        (httpx.Response(200, text="." * 17_000), "invalid_token_response", False),
        (
            httpx.Response(
                200,
                content=b'{"token_type":"Bearer","access_token":"a","access_token":"b","expires_in":120}',
            ),
            "invalid_token_response",
            False,
        ),
        (httpx.Response(200, json={}), "invalid_token_response", False),
        (httpx.Response(200, json={**GRANT, "expires_in": True}), "invalid_token_response", False),
        (
            httpx.Response(200, json={**GRANT, "access_token": "a\r\nb"}),
            "invalid_token_response",
            False,
        ),
    ],
)
async def test_invalid_grant_never_sends_event(reply, code, retryable):
    def respond(request):
        assert request.url.path == "/oauth/token"
        return reply

    async with connect(respond) as http:
        with pytest.raises(DeliveryError) as caught:
            await partner(http).deliver(uuid4(), PAYLOAD)
    assert (str(caught.value), caught.value.retryable) == (code, retryable)


async def test_compressed_grant_is_rejected_before_reading_it():
    async def body():
        pytest.fail("Unexpected body read")
        yield b""

    response = httpx.Response(200, headers={"Content-Encoding": "gzip"}, content=body())
    async with connect(lambda request: response) as http:
        with pytest.raises(DeliveryError, match="invalid_token_response"):
            await partner(http).deliver(uuid4(), PAYLOAD)
    assert response.is_closed


async def test_network_failure_never_leaks_response_details():
    def respond(request):
        raise httpx.ReadTimeout("private details")

    async with connect(respond) as http:
        with pytest.raises(DeliveryError) as caught:
            await partner(http).deliver(uuid4(), PAYLOAD)
    assert str(caught.value) == "upstream_unavailable"
    assert caught.value.retryable
