"""Exercise the HTTP boundary, real spool, OAuth client and simulated calendar API."""

import asyncio
import hmac
import json
import secrets
import sqlite3
import time
from unittest.mock import AsyncMock
from uuid import UUID, uuid4

import httpx
import pytest

from app import hosted
from app.integrations.client import DeliveryError
from app.integrations.queue import DeliveryQueue, QueueFull
from app.integrations.webhook import MAX_BODY, PATH, create_webhook
from scripts import calendar_relay as relay


@pytest.fixture
def payload():
    return {
        "event_id": str(uuid4()),
        "tool": "book_appointment",
        "appointment_id": str(uuid4()),
        "version": 1,
    }


@pytest.fixture
def secret():
    return secrets.token_bytes(32)


@pytest.fixture
def queue(tmp_path):
    return DeliveryQueue(tmp_path / "test.sqlite")


@pytest.fixture
async def incoming(queue, secret):
    transport = httpx.ASGITransport(app=create_webhook(queue, secret))
    async with httpx.AsyncClient(transport=transport, base_url="http://relay.test") as client:
        yield client


def signed(secret, body, offset=0):
    # Construct independently, including the original whitespace and timestamp.
    stamp = str(int(time.time()) + offset)
    digest = hmac.new(secret, stamp.encode() + b"." + body, "sha256").hexdigest()
    return [
        ("Content-Type", "application/json"),
        ("X-Calendar-Timestamp", stamp),
        ("X-Calendar-Signature", f"v1={digest}"),
    ]


async def test_signature_precedes_json_and_enqueue(incoming, payload, secret, queue):
    body = json.dumps(payload).encode()
    valid = signed(secret, body)
    for headers in (
        [],
        signed(secret, body, -400),
        signed(secret, body, 400),
        valid + valid[-1:],
        valid + valid[1:2],
        signed(secrets.token_bytes(32), body),
        signed(secret, body + b" "),
    ):
        denied = await incoming.post(PATH, content=body, headers=headers)
        assert denied.status_code == 401
    assert await queue.status(UUID(payload["event_id"])) is None
    assert (await incoming.post(PATH, content=body, headers=valid)).status_code == 202
    replay = await incoming.post(PATH, content=body, headers=valid)
    assert replay.status_code == 200
    assert replay.json() == {"duplicate": True, "event_id": payload["event_id"]}
    changed = json.dumps(payload | {"version": 2}).encode()
    response = await incoming.post(PATH, content=changed, headers=signed(secret, changed))
    assert response.status_code == 409


async def test_closed_event_contract(incoming, payload, secret):
    raw = json.dumps(payload).encode()
    for body in (
        b"{",
        raw[:-1] + b', "version": 2}',
        json.dumps(payload | {"title": "private text"}).encode(),
        json.dumps(payload | {"tool": "unrelated_event"}).encode(),
        json.dumps(payload | {"version": True}).encode(),
        b"\xff",
    ):
        result = await incoming.post(PATH, content=body, headers=signed(secret, body))
        assert result.status_code == 422 and "private text" not in result.text
    headers = signed(secret, raw)
    assert (await incoming.post(PATH, content=raw, headers=headers[1:])).status_code == 415

    conflicting = headers + [("Content-Type", "text/plain")]
    assert (await incoming.post(PATH, content=raw, headers=conflicting)).status_code == 415

    async def stream():
        yield b"x" * MAX_BODY
        yield b"x"

    assert (await incoming.post(PATH, content=stream(), headers=headers)).status_code == 413
    with pytest.raises(ValueError):
        create_webhook(None, b"short")


@pytest.mark.parametrize("failure", [QueueFull, sqlite3.OperationalError])
async def test_unavailable_queue_is_never_acknowledged(incoming, queue, failure, payload, secret):
    queue.enqueue = AsyncMock(side_effect=failure)
    body = json.dumps(payload).encode()
    response = await incoming.post(PATH, content=body, headers=signed(secret, body))
    assert response.status_code == 503
    assert response.headers["retry-after"] == "30"


async def test_hosted_demo_runs_the_whole_pipeline_without_credentials(monkeypatch):
    monkeypatch.setenv("DOMESLY_PUBLIC_HOST", "example.test")
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=hosted.app), base_url="https://example.test"
    ) as http:
        path = (await http.get("/")).json()["integration_demo"]
        response = await http.get(path)
        assert response.status_code == 200
        assert response.json() == {
            "mode": "simulated",
            "verified": True,
            "webhook": {"tampered": 401, "accepted": 202, "duplicate": 200},
            "partner_http": [401, 429, 503, 503, 200],
            "token_grants": 2,
            "retry_after_respected": True,
            "before_redrive": "dead",
            "after_redrive": "delivered",
            "delivered_events": 1,
        }
        assert (await http.get(path, headers={"Host": "unknown.test"})).status_code == 400
        assert (await http.post(PATH)).status_code == 401
        async with hosted._demo_lock:
            busy = await http.get(path)
            assert busy.status_code == 429 and busy.headers["retry-after"] == "1"


@pytest.mark.parametrize(
    "origin",
    [
        "",
        "http://example.com",
        "https://user:pass@example.com",
        "https://example.com/path",
        "https://example.com/?x=123",
        "https://example.com/#here",
        "file:///tmp/example",
    ],
)
def test_relay_rejects_unsafe_partner_origins(monkeypatch, origin):
    monkeypatch.setenv("PARTNER_URL", origin)
    with pytest.raises(SystemExit):
        relay.partner_origin()


async def test_worker_lifecycle_and_operator_redrive(tmp_path, monkeypatch, capsys):
    for name, value in {
        "PARTNER_URL": "http://127.0.0.1:8011",
        "PARTNER_CLIENT_ID": "demo-client",
        "PARTNER_CLIENT_SECRET": "demo-secret",
        "PARTNER_REFRESH_TOKEN": "demo-refresh",
        "WEBHOOK_SECRET": secrets.token_hex(32),
        "RELAY_DIRECTORY": str(tmp_path),
    }.items():
        monkeypatch.setenv(name, value)
    queue = relay.open_queue()
    server = relay.service(queue)
    started = asyncio.Event()

    async def idle(client):
        started.set()
        return False

    monkeypatch.setattr(queue, "run_one", idle)
    async with server.router.lifespan_context(server):
        await asyncio.wait_for(started.wait(), 2)

    event = uuid4()
    await queue.enqueue(event, b"{}")
    spool = DeliveryQueue(tmp_path / "events.db")
    client = AsyncMock()
    client.deliver.side_effect = DeliveryError("rejected", retryable=False)
    assert await spool.run_one(client)

    async def command(*args):
        monkeypatch.setattr("sys.argv", ["relay", *map(str, args)])
        await asyncio.to_thread(relay.main)
        return capsys.readouterr().out.strip()

    assert await command("dead") == f"{event} rejected"
    assert await command("redrive", event) == "queued"
    assert await command("status", event) == "pending"
    with pytest.raises(SystemExit):
        await command("redrive", event)


def test_private_spool_is_required(tmp_path, monkeypatch):
    directory = tmp_path / "relay"
    monkeypatch.setenv("RELAY_DIRECTORY", str(directory))
    relay.open_queue()
    db = directory / "events.db"
    assert db.stat().st_mode & 0o077 == 0
    directory.chmod(0o755)
    with pytest.raises(SystemExit, match="private relay"):
        relay.open_queue()
    directory.chmod(0o700)
    db.chmod(0o644)
    with pytest.raises(SystemExit, match="private database"):
        relay.open_queue()
    db.unlink()
    db.symlink_to(tmp_path / "another-file")
    with pytest.raises(SystemExit, match="regular database"):
        relay.open_queue()
