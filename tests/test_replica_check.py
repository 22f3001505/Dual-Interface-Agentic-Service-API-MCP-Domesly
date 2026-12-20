"""Guard isolated replica discovery, scheduling, budget checks and measurements."""

import asyncio
from unittest.mock import Mock

import httpx
import pytest

from scripts import replica_check
from scripts.load_check import Usage, record_sample


def test_only_distinct_isolated_loopback_ports(monkeypatch):
    ports = Mock(side_effect=["127.0.0.1:8001", "127.0.0.1:8002"])
    monkeypatch.setattr(replica_check.subprocess, "check_output", ports)
    monkeypatch.setenv("COMPOSE_PROJECT_NAME", "domesly")
    with pytest.raises(SystemExit):
        replica_check.endpoints("mcp")
    ports.assert_not_called()
    monkeypatch.setenv("COMPOSE_PROJECT_NAME", "domesly-check-sample")
    assert replica_check.endpoints("mcp") == (
        "http://127.0.0.1:8001/mcp",
        "http://127.0.0.1:8002/mcp",
    )
    assert [call.args[0][4] for call in ports.call_args_list] == ["1", "2"]
    for second in ["127.0.0.1:8001", "0.0.0.0:8002", "example.org:8002"]:
        ports.side_effect = ["127.0.0.1:8001", second]
        with pytest.raises(RuntimeError):
            replica_check.endpoints("api")


def test_second_replica_has_separate_samples():
    usage = {"api": Usage(), "api-2": Usage()}
    record_sample("domesly-check-id-api-1 50% 80MiB / 4GiB", usage)
    record_sample("domesly-check-id-api-2 75% 90MiB / 4GiB", usage)
    assert usage == {"api": Usage([50], [80]), "api-2": Usage([75], [90])}


async def test_new_burst_launches_even_if_first_workflow_is_blocked(monkeypatch):
    release = asyncio.Event()
    visited = []
    chats = []

    async def race(index):
        visited.append(index)
        if index == 0:
            await release.wait()

    async def chat(index):
        chats.append(index)
        if index == 1:
            release.set()

    sleep = asyncio.sleep
    monkeypatch.setattr(replica_check.asyncio, "sleep", lambda _: sleep(0))
    async with asyncio.timeout(1):
        await replica_check.fixed_arrivals(2, race, chat)
    assert sorted(visited) == list(range(8))
    assert chats == [0, 1]


async def test_overload_stops_new_work_and_cancels_blocked_tasks(monkeypatch):
    running = set()

    async def stuck(index):
        task = asyncio.current_task()
        running.add(task)
        try:
            await asyncio.Event().wait()
        finally:
            running.remove(task)

    sleep = asyncio.sleep
    monkeypatch.setattr(replica_check.asyncio, "sleep", lambda _: sleep(0))
    with pytest.raises(ExceptionGroup) as raised:
        await replica_check.fixed_arrivals(4, stuck, stuck)
    assert "overloaded after 3 bursts" in str(raised.value.exceptions[0])
    assert not running


@pytest.mark.parametrize("shared", [True, False])
async def test_budget_check_detects_per_process_counters(monkeypatch, shared):
    counters = {}
    hosts = []

    def send(request):
        hosts.append(request.url.port)
        key = 0 if shared else request.url.port
        counters[key] = counters.get(key, 0) + 1
        if counters[key] > 60:
            return httpx.Response(429, json={"error": {"code": "rate_limit"}})
        return httpx.Response(422, json={"error": {"code": "validation"}})

    monkeypatch.setenv("COMPOSE_PROJECT_NAME", "domesly-check-sample")
    monkeypatch.setattr(replica_check, "admin_sql", Mock())
    client = httpx.AsyncClient(transport=httpx.MockTransport(send))
    monkeypatch.setattr(replica_check.httpx, "AsyncClient", Mock(return_value=client))
    targets = ("http://127.0.0.1:8001", "http://127.0.0.1:8002")
    if shared:
        await replica_check.verify_agent_limit(targets, {})
        assert hosts == [8001, 8002] * 31
    else:
        with pytest.raises(AssertionError):
            await replica_check.verify_agent_limit(targets, {})
