"""Verify shared state and fixed-rate workflows across pairs of Docker replicas."""

import asyncio
import re
import subprocess
from collections.abc import Callable, Coroutine
from time import monotonic
from typing import Any
from uuid import uuid4

import httpx
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client

from scripts.calendar_benchmark import database_metrics
from scripts.recovery import admin_sql, require_disposable

Workflow = Callable[[int], Coroutine[Any, Any, None]]


def endpoints(service: str) -> tuple[str, str]:
    """Only send bearer tokens to distinct loopback ports of this isolated project."""
    require_disposable()

    def target(index: int) -> str:
        address = subprocess.check_output(
            ["docker", "compose", "port", "--index", str(index), service, "8080"],
            text=True,
            timeout=10,
        ).strip()
        if not re.fullmatch(r"127\.0\.0\.1:[0-9]+", address):
            raise RuntimeError(f"Expected one loopback port for {service}-{index}")
        return f"http://{address}" + ("/mcp" if service == "mcp" else "/api/v1")

    first, second = target(1), target(2)
    if first == second:
        raise RuntimeError(f"The {service} replicas share a port")
    return first, second


async def verify_mcp_replay(headers: dict[str, str]) -> None:
    """Race identical writes over separate initialized MCP sessions before timing."""
    urls = endpoints("mcp")
    args = {
        "operation_id": str(uuid4()),
        "title": "Cross-replica booking",
        "start_at": "2399-01-01T10:00:00Z",
        "end_at": "2399-01-01T10:30:00Z",
        "timezone": "UTC",
    }
    ready = asyncio.Barrier(2)

    async def book(url: str) -> str:
        async with (
            httpx.AsyncClient(headers=headers, timeout=12, trust_env=False) as http,
            streamable_http_client(url, http_client=http) as (read, write, _),
            ClientSession(read, write) as session,
        ):
            await session.initialize()
            await ready.wait()
            result = await session.call_tool("book_appointment", args)
            assert (
                not result.isError and result.structuredContent and result.structuredContent["ok"]
            )
            return str(result.structuredContent["data"]["id"])

    before = database_metrics()
    async with asyncio.timeout(30), asyncio.TaskGroup() as group:
        first, second = (group.create_task(book(url)) for url in urls)
    assert first.result() == second.result()
    after = database_metrics()
    assert after["committed"] == before["committed"] + 1
    assert after["replayed"] == before["replayed"] + 1
    print("Both MCP replicas returned one booking. Verified one commit and one replay.", flush=True)


async def verify_agent_limit(agents: tuple[str, str], headers: dict[str, str]) -> None:
    """Exercise one shared 60-request window after the timed workload ends."""
    require_disposable()
    admin_sql("DELETE FROM request_budgets WHERE service = 'agent'")
    async with (
        asyncio.timeout(30),
        httpx.AsyncClient(headers=headers, timeout=5, trust_env=False) as client,
    ):
        for request in range(62):
            # Invalid UUIDs reach the authenticated rate check, then stop at
            # input validation without creating or retrieving conversations.
            url = agents[request % 2] + "/conversations/invalid/messages"
            result = await client.get(url)
            expected = (422, "validation") if request < 60 else (429, "rate_limit")
            assert (result.status_code, result.json()["error"]["code"]) == expected, (
                request + 1,
                result.status_code,
            )
    print("One shared agent limit. Both replicas returned 429 after 60 requests combined.")


async def fixed_arrivals(seconds: int, race: Workflow, chat: Workflow) -> None:
    """Start one burst per second, independent of earlier response completion."""
    active: set[asyncio.Task[None]] = set()
    start = monotonic()
    lag = 0.0
    peak = 0
    async with asyncio.TaskGroup() as group:
        for tick in range(seconds):
            deadline = start + tick
            await asyncio.sleep(max(0, deadline - monotonic()))
            lag = max(lag, monotonic() - deadline)
            # Fail on a missed burst or excess backlog. Never silently turn this
            # into a closed-loop workload, drop requests or queue unbounded work.
            if lag >= 1 or len(active) + 5 > 15:
                raise RuntimeError(f"Load generator overloaded after {tick} bursts")
            for task in [
                *(group.create_task(race(4 * tick + i)) for i in range(4)),
                group.create_task(chat(tick)),
            ]:
                active.add(task)
                task.add_done_callback(active.discard)
            peak = max(peak, len(active))
            if (tick + 1) % 30 == 0:
                print(f"Replica load: {tick + 1} bursts scheduled.", flush=True)
        await asyncio.sleep(max(0, start + seconds - monotonic()))
    print(
        f"Fixed arrivals: {seconds} bursts at one per second, 4 races and 1 chat per burst. "
        f"Maximum launch lag {lag * 1000:.1f} ms. Peak {peak} workflows in flight."
    )
