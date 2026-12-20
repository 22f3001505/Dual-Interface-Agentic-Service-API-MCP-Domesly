"""Exercise real REST, MCP and agent endpoints. Leaves one cancelled synthetic booking."""

import argparse
import asyncio
import os
import subprocess
from datetime import UTC, datetime, timedelta
from typing import Any
from urllib.parse import urlsplit
from uuid import UUID, uuid4

import httpx
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client

from app import PROJECT_TITLE
from app.integrations.demo import run_demo
from app.integrations.webhook import CalendarEvent

LOCAL = tuple(f"http://127.0.0.1:{port}" for port in (8000, 8001, 8002))


class CheckFailed(Exception):
    """Only include public diagnostic text here."""


def check(condition: object, message: str) -> None:
    if not condition:
        raise CheckFailed(message)


def base_url(value: str) -> str:
    url = urlsplit(value)
    if (
        not url.hostname
        or url.username is not None
        or url.query
        or url.fragment
        or not (
            url.scheme == "https"
            or (url.scheme == "http" and url.hostname in {"127.0.0.1", "localhost", "::1"})
        )
    ):
        raise argparse.ArgumentTypeError(
            "Use an HTTPS base URL or local HTTP with no credentials, query or fragment."
        )
    return value.rstrip("/")


def token_for(api: str, mcp: str, agent: str) -> str:
    if token := os.getenv("DOMESLY_TOKEN", "").strip():
        return token
    check((api, mcp, agent) == LOCAL, "Set DOMESLY_TOKEN for custom endpoints.")
    return subprocess.check_output(
        ["docker", "compose", "run", "--rm", "-T", "--no-deps", "bootstrap", "token", "Alice"],
        text=True,
        timeout=30,
    ).strip()


async def check_agent(http: httpx.AsyncClient, agent: str, appointment: str, title: str) -> None:
    created = await http.post(f"{agent}/conversations", json={"timezone": "UTC"})
    cid = UUID(created.raise_for_status().json()["id"])
    path = f"{agent}/conversations/{cid}"

    async def ask(prompt: str, **fields: str) -> dict[str, Any]:
        response = await http.post(
            f"{path}/messages",
            headers={"Idempotency-Key": str(uuid4())},
            json={"message": prompt, **fields},
        )
        data: dict[str, Any] = response.raise_for_status().json()
        check(data["status"] == "completed", "Agent reported an uncertain outcome.")
        return data

    shown = await ask(f"Show {appointment}.")
    check(
        title in shown["reply"] and appointment in shown["reply"],
        "Agent selected the wrong meeting.",
    )
    preview = await ask("Cancel it.")
    check(
        preview["reply"].startswith("Cancel ")
        and appointment in preview["reply"]
        and preview.get("proposal_id"),
        "Cancellation preview did not match the fixture.",
    )
    result = await ask("Yes.", proposal_id=preview["proposal_id"])
    check(
        appointment in result["reply"] and result["reply"].startswith("Meeting cancelled"),
        "Agent did not confirm cancellation.",
    )
    steps = (await http.get(f"{path}/runs")).raise_for_status().json()
    events = {(step["turn_id"], step["event"]["tool"], step["event"]["status"]) for step in steps}
    check(
        {
            (shown["turn_id"], "get_appointment", "ok"),
            (preview["turn_id"], "cancel_appointment", "proposed"),
            (result["turn_id"], "cancel_appointment", "committed"),
        }
        <= events,
        "Missing verified MCP events in agent run history.",
    )
    print(
        "PASS  Agent inspected the booking, resolved ‘it’, requested approval and committed cancellation."
    )


async def exercise(http: httpx.AsyncClient, session: ClientSession, api: str, agent: str) -> None:
    await session.initialize()
    tools = {tool.name for tool in (await session.list_tools()).tools}
    check(
        {"book_appointment", "get_appointment", "cancel_appointment"} <= tools,
        "Incomplete MCP catalog.",
    )
    missing = await session.call_tool("get_appointment", {"appointment_id": str(uuid4())})
    check(
        missing.isError
        and (missing.structuredContent or {}).get("error", {}).get("code") == "not_found",
        "MCP did not reject a missing appointment.",
    )
    print(f"PASS  Discovered {len(tools)} MCP tools and verified not_found.")

    start = datetime(2080, 1, 1, tzinfo=UTC) + timedelta(hours=uuid4().int % 876000)
    operation = str(uuid4())
    title = f"{PROJECT_TITLE} evaluation {operation}"
    body = {
        "title": title,
        "start_at": start.isoformat(),
        "end_at": (start + timedelta(minutes=30)).isoformat(),
        "timezone": "UTC",
    }
    print(f"Booking operation {operation}", flush=True)
    booking = await session.call_tool("book_appointment", {**body, "operation_id": operation})
    payload = booking.structuredContent or {}
    check(not booking.isError and payload.get("ok") is True, "MCP booking failed.")
    saved = payload["data"]
    appointment = str(UUID(saved["id"]))
    item = f"{api}/appointments/{appointment}"
    check(saved["title"] == title and saved["version"] == 1, "Unexpected MCP booking result.")
    cancelled = False
    try:

        async def replay(name: str) -> httpx.Response:
            return await http.post(
                f"{api}/appointments",
                headers={"Idempotency-Key": operation},
                json={**body, "title": name},
            )

        same = await replay(title)
        check(same.status_code == 201 and same.json() == saved, "REST replay differed from MCP.")
        changed = await replay("Different payload")
        check(
            changed.status_code == 409
            and changed.json()["error"]["code"] == "idempotency_conflict",
            "Reused key with changed input was not rejected.",
        )
        check(
            (await http.get(item)).raise_for_status().json() == saved,
            "REST readback changed after replay.",
        )
        print(
            f"PASS  MCP booking {appointment}, REST replay, HTTP 409 and unchanged database readback."
        )
        await check_agent(http, agent, appointment, title)
        final = (await http.get(item)).raise_for_status().json()
        cancelled = final["status"] == "cancelled"
        check(
            cancelled and final["version"] == 2, "Unexpected final appointment version or status."
        )
        history = (await http.get(f"{item}/history")).raise_for_status().json()["events"]
        check(
            [(e["version"], e["tool"]) for e in history]
            == [(2, "cancel_appointment"), (1, "book_appointment")],
            "Unexpected committed history.",
        )
        print("PASS  PostgreSQL-backed history returned exactly one booking and one cancellation.")
        event = CalendarEvent(
            event_id=uuid4(),
            appointment_id=UUID(appointment),
            tool=history[0]["tool"],
            version=history[0]["version"],
        )
        report = await run_demo(event)
        check(report["verified"], "Calendar partner simulation failed.")
        print("PASS  Signed webhook, partner 401 refresh, 429 backoff and DLQ redrive verified.")
    finally:
        if not cancelled:
            # Only clean up an unchanged synthetic booking, even after an agent failure.
            cleanup = await http.post(
                f"{item}/cancel",
                params={"expected_version": 1},
                headers={"Idempotency-Key": str(uuid4())},
            )
            if cleanup.status_code != 200:
                current = (await http.get(item)).raise_for_status().json()
                check(current["status"] == "cancelled", f"Check fixture {appointment} manually.")


async def evaluate(api: str, mcp: str, agent: str, token: str) -> None:
    headers = {"Authorization": f"Bearer {token}"}
    async with (
        httpx.AsyncClient(headers=headers, timeout=75, trust_env=False) as http,
        streamable_http_client(f"{mcp}/mcp", http_client=http) as (read, write, _),
        ClientSession(read, write) as session,
    ):
        await exercise(http, session, f"{api}/api/v1", f"{agent}/api/v1")


def diagnostic(exc: BaseException) -> str:
    # MCP's task groups may wrap HTTP exceptions. Never print raw responses or headers.
    if isinstance(exc, BaseExceptionGroup):
        return diagnostic(exc.exceptions[0])
    if isinstance(exc, httpx.HTTPStatusError):
        return f"HTTP {exc.response.status_code} at {exc.request.url.path}"
    return str(exc) if isinstance(exc, CheckFailed) else type(exc).__name__


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    for name, default in zip(("api", "mcp", "agent"), LOCAL, strict=True):
        parser.add_argument(
            f"--{name}-url", type=base_url, default=default, help=f"Base URL, default {default}"
        )
    args = parser.parse_args()
    targets = (args.api_url, args.mcp_url, args.agent_url)
    try:
        asyncio.run(evaluate(*targets, token_for(*targets)))
    except Exception as exc:
        raise SystemExit(f"FAIL  {diagnostic(exc)}") from None


if __name__ == "__main__":
    main()
