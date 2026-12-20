"""Exercise success accounting and failure detection without Docker."""

import asyncio
import json
from unittest.mock import Mock
from uuid import uuid4

import httpx
import pytest

from app.identity import USERS
from scripts import capacity_check as check

TARGETS = ("http://127.0.0.1:18100", "http://127.0.0.1:18101")


async def test_workers_bound_concurrency_and_exclude_errors_from_throughput(monkeypatch, capsys):
    monkeypatch.setattr(check, "monotonic", Mock(side_effect=range(100)))
    active = peak = 0

    async def send(index):
        nonlocal active, peak
        active += 1
        peak = max(peak, active)
        await asyncio.sleep(0)
        active -= 1
        if index == 0:
            raise httpx.ReadTimeout("timeout")
        if index == 1:
            return check.failure(httpx.Response(503, text="overloaded"))
        if index == 2:
            return check.failure(httpx.Response(429, json={"error": {"code": "rate_limit"}}))
        if index == 3:
            return check.failure(httpx.Response(429, text="malformed"))
        return "read"

    outcomes = await check.measure("REST", 2, 5, send)
    assert peak == 2
    assert outcomes == {
        "read": 1,
        "timeout": 1,
        "unexpected_503": 1,
        "rate_limit": 1,
        "invalid_body": 1,
    }
    assert "successful=0.09 req/s" in capsys.readouterr().out


async def test_wrong_private_record_or_owner_cannot_count_as_success():
    ids = [str(uuid4()) for _ in check.PEOPLE]
    people = [{"actor": name} for name in check.PEOPLE]
    name = check.PEOPLE[1]
    appointment = {
        "id": ids[1],
        "organizer_id": str(USERS[name]),
        "title": f"Private calendar {name}",
        "members": [{"id": str(USERS[name]), "name": name, "role": "organizer"}],
        "timezone": "UTC",
        "start_at": "2400-01-01T10:00:00Z",
        "end_at": "2400-01-01T10:30:00Z",
        "status": "scheduled",
        "version": 1,
    }

    def respond(request):
        assert request.headers["actor"] == name
        assert request.url.path == "/appointments/" + ids[1]
        return httpx.Response(200, json=appointment)

    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
        assert await check.calendar_request(client, TARGETS, people, ids, 1) == "read"
        appointment["id"] = ids[0]
        assert await check.calendar_request(client, TARGETS, people, ids, 1) == "incorrect"
        appointment.update(id=ids[1], organizer_id=str(USERS["Alice"]))
        appointment["members"][0].update(id=str(USERS["Alice"]), name="Alice")
        assert await check.calendar_request(client, TARGETS, people, ids, 1) == "incorrect"


async def test_agent_burst_consumes_creation_and_splits_valid_traffic_evenly():
    conversation = str(uuid4())
    ports = []

    def respond(request):
        if request.method == "POST":
            return httpx.Response(201, json={"id": conversation})
        assert request.url.path == f"/conversations/{conversation}/messages"
        ports.append(request.url.port)
        if len(ports) > 59:
            return httpx.Response(429, json={"error": {"code": "rate_limit"}})
        return httpx.Response(200, json=[])

    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
        assert await check.agent_burst(client, TARGETS, {}) == {"read": 59, "rate_limit": 21}
    assert ports == [18100, 18101] * 40


def test_fallback_or_missing_http_evidence_fails(monkeypatch):
    monkeypatch.setenv("COMPOSE_PROJECT_NAME", "domesly-check-test")

    def event(service, local=False):
        return json.dumps({"service": service, "event": "http", "local_quota": local}) + "\n"

    logs = Mock(return_value=event("api") * 20 + event("agent") * 81)
    monkeypatch.setattr(check.subprocess, "check_output", logs)
    check.verify_admissions(16)
    logs.return_value = event("api") * 20 + event("agent") * 80
    with pytest.raises(AssertionError):
        check.verify_admissions(16)
    logs.return_value += event("agent", True)
    with pytest.raises(AssertionError):
        check.verify_admissions(16)


def test_storage_rejects_duplicate_audits_or_missing_slots(monkeypatch):
    metrics = {
        "committed": 8,
        "reads": 12,
        "replayed": 0,
        "conflicts": 0,
        "deadlocks": 0,
        "idle_transactions": 0,
    }
    monkeypatch.setattr(check, "database_metrics", Mock(return_value=metrics))
    rows = Mock(return_value="8|8|8|20|20\n")
    monkeypatch.setattr(check, "admin_sql", rows)
    check.verify_storage(16)
    for rows.return_value in ["8|8|8|20|19", "8|7|8|20|20", "8|8|7|20|20"]:
        with pytest.raises(AssertionError):
            check.verify_storage(16)
