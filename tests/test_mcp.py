"""An independent MCP client talking to the running Compose services over HTTP."""

import json
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import uuid4

import httpx
import pytest
from jsonschema import Draft202012Validator
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client
from mcp.types import TextContent

pytestmark = pytest.mark.integration

WRITES = {
    "book_appointment",
    "reschedule_appointment",
    "cancel_appointment",
    "add_meeting_member",
    "update_meeting_member",
    "remove_meeting_member",
}
READS = {
    "get_workspace",
    "get_appointment",
    "list_appointments",
    "check_availability",
    "find_users",
    "get_operation_status",
    "appointment_history",
    "list_meeting_members",
}


@asynccontextmanager
async def connect(url: str, headers: dict[str, str]) -> AsyncIterator[ClientSession]:
    async with (
        httpx.AsyncClient(headers=headers, timeout=10, trust_env=False) as http,
        streamable_http_client(url, http_client=http) as (read, write, _),
        ClientSession(read, write) as session,
    ):
        info = await session.initialize()
        assert info.serverInfo.name == "Dual Interface Agentic Service (API & MCP, (Domesly))"
        assert info.capabilities.tools is not None
        yield session


async def call(session: ClientSession, tool: str, **arguments: Any) -> dict[str, Any]:
    if tool in WRITES:
        arguments.setdefault("operation_id", str(uuid4()))
    result = await session.call_tool(tool, arguments)
    assert not result.isError, result.structuredContent
    assert result.structuredContent and result.structuredContent["ok"] is True
    content = result.content[0]
    assert isinstance(content, TextContent)
    assert json.loads(content.text) == result.structuredContent
    return result.structuredContent["data"]


async def test_discovery(mcp_url: str, headers: dict[str, str]) -> None:
    async with connect(mcp_url, headers) as session:
        tools = (await session.list_tools()).tools
        assert {tool.name for tool in tools} == READS | WRITES
        for tool in tools:
            assert tool.description and tool.annotations
            assert tool.annotations.readOnlyHint == (tool.name in READS)
            assert tool.inputSchema["additionalProperties"] is False
            assert tool.outputSchema is not None
            Draft202012Validator.check_schema(tool.inputSchema)
            Draft202012Validator.check_schema(tool.outputSchema)
            if tool.name in WRITES:
                assert "operation_id" in tool.inputSchema["required"]
                assert tool.annotations.idempotentHint


async def test_workspace_matches_rest_and_is_scoped_to_the_caller(
    api_url: str,
    headers: dict[str, str],
    other_headers: dict[str, str],
    mcp_url: str,
    user_ids: dict[str, str],
) -> None:
    async with (
        connect(mcp_url, headers) as session,
        httpx.AsyncClient(trust_env=False) as api,
    ):
        url = f"{api_url}/workspace"
        assert (await api.get(url)).status_code == 401
        first = await api.get(url, headers=headers)
        assert first.status_code == 200
        workspace = await call(session, "get_workspace")
        assert first.json() == workspace
        assert workspace["me"]["id"] == user_ids["Alice"]
        assert {user["id"] for user in workspace["users"]} == set(user_ids.values())
        other = await api.get(url, headers=other_headers)
        assert other.json()["me"]["id"] == user_ids["Sam"]
        spoof = await api.get(url, params={"actor_id": user_ids["Sam"]}, headers=headers)
        assert spoof.status_code == 422


async def test_tool_lifecycle_and_rest_replay(
    api_url: str,
    headers: dict[str, str],
    mcp_url: str,
    other_headers: dict[str, str],
    user_ids: dict[str, str],
) -> None:
    async with connect(mcp_url, headers) as session:
        start = datetime(2040, 1, 1, tzinfo=UTC) + timedelta(days=uuid4().int % 20_000)
        window = {
            "start_at": start.isoformat(),
            "end_at": (start + timedelta(minutes=30)).isoformat(),
            "timezone": "UTC",
        }
        person = (await call(session, "find_users", query="Sam"))["users"][0]
        assert person["id"] == user_ids["Sam"]
        assert (await call(session, "check_availability", **window))["available"]
        key = str(uuid4())
        body = {"title": "Protocol review", **window}
        booked = await call(session, "book_appointment", operation_id=key, **body)
        appointment = {"appointment_id": booked["id"]}
        assert booked["organizer_id"] == user_ids["Alice"]
        async with httpx.AsyncClient(headers=headers, trust_env=False) as api:
            replay = await api.post(
                f"{api_url}/appointments", json=body, headers={"Idempotency-Key": key}
            )
            assert replay.status_code == 201
            assert replay.json() == booked
        operation = await call(session, "get_operation_status", operation_id=key)
        assert operation == {"status": "committed", "tool": "book_appointment", "result": booked}
        assert await call(session, "get_appointment", **appointment) == booked
        assert not (await call(session, "check_availability", **window))["available"]
        page = await call(
            session,
            "list_appointments",
            start_at=window["start_at"],
            end_at=window["end_at"],
            status="scheduled",
            limit=1,
        )
        assert page["appointments"] == [booked]

        member = {**appointment, "user_id": person["id"]}
        await call(session, "add_meeting_member", **member)
        async with connect(mcp_url, other_headers) as guest:
            visible = await call(guest, "get_appointment", **appointment)
            assert visible["id"] == booked["id"]
            denied = await guest.call_tool(
                "cancel_appointment", {**appointment, "operation_id": str(uuid4())}
            )
            assert denied.isError and denied.structuredContent
            assert denied.structuredContent["error"]["code"] == "forbidden"

        await call(session, "update_meeting_member", role="optional", **member)
        attendees = await call(session, "list_meeting_members", **appointment)
        assert {"id": person["id"], "name": person["name"], "role": "optional"} in attendees[
            "members"
        ]
        updated = await call(session, "remove_meeting_member", **member)
        assert updated["members"] == booked["members"]
        moved = await call(
            session,
            "reschedule_appointment",
            **appointment,
            timezone="UTC",
            start_at=(start + timedelta(hours=2)).isoformat(),
            end_at=(start + timedelta(hours=3)).isoformat(),
            expected_version=updated["version"],
        )
        assert moved["id"] == booked["id"] and moved["version"] == updated["version"] + 1
        first = await call(session, "appointment_history", limit=2, **appointment)
        assert [row["version"] for row in first["events"]] == [5, 4]
        assert first["next_before_version"] == 4
        cancelled = await call(session, "cancel_appointment", **appointment)
        assert cancelled["status"] == "cancelled"
        events = (await call(session, "appointment_history", **appointment))["events"]
        assert {event["tool"] for event in events} == WRITES
        assert len(events) == len(WRITES)
        # Cancellation adds a newer event between pages. Switching transports
        # must neither repeat the old boundary nor skip older changes.
        url = f"{api_url}/appointments/{booked['id']}/history"
        params = {"limit": 2, "before_version": first["next_before_version"]}
        async with httpx.AsyncClient(headers=headers, trust_env=False) as api:
            second = (await api.get(url, params=params)).raise_for_status().json()
            assert second["next_before_version"] == 2
            inaccessible = await api.get(url, headers=other_headers, params=params)
            assert inaccessible.status_code == 404
        last = await call(
            session,
            "appointment_history",
            limit=1,
            before_version=second["next_before_version"],
            **appointment,
        )
        assert last["next_before_version"] is None
        assert first["events"] + second["events"] + last["events"] == events[1:]
        empty = await call(session, "appointment_history", before_version=1, **appointment)
        assert empty == {"events": [], "next_before_version": None}


@pytest.mark.parametrize(
    "name,arguments",
    [
        ("get_appointment", {"appointment_id": "untrusted-text"}),
        ("get_workspace", {"actor_id": "untrusted-text"}),
        ("find_users", {"query": "Sam", "actor_id": "untrusted-text"}),
        ("list_appointments", {"limit": 101}),
        ("list_appointments", {"limit": True}),
        ("list_appointments", {"cursor": "untrusted-text"}),
        ("appointment_history", {"appointment_id": str(uuid4()), "limit": 101}),
        ("appointment_history", {"appointment_id": str(uuid4()), "before_version": "4"}),
        ("cancel_appointment", {"appointment_id": str(uuid4())}),
        ("execute_sql", {"sql": "untrusted-text"}),
    ],
)
async def test_invalid_tools_and_arguments_are_sanitized(
    mcp_url: str, headers: dict[str, str], name: str, arguments: dict[str, Any]
) -> None:
    async with connect(mcp_url, headers) as session:
        result = await session.call_tool(name, arguments)
        assert result.isError and result.structuredContent
        assert result.structuredContent["error"]["code"] in {"validation", "unknown_tool"}
        assert "untrusted-text" not in result.model_dump_json()


async def test_transport_boundary(mcp_url: str, headers: dict[str, str]) -> None:
    async with httpx.AsyncClient(trust_env=False) as client:
        assert (await client.post(mcp_url, json={})).status_code == 401
        invalid_origin = await client.post(
            mcp_url, headers={**headers, "Origin": "https://untrusted.example"}, json={}
        )
        assert invalid_origin.status_code == 403
    async with connect(mcp_url, {**headers, "Origin": mcp_url.removesuffix("/mcp")}) as session:
        assert len((await session.list_tools()).tools) == len(READS | WRITES)


async def test_equal_start_times_page_across_rest_and_mcp_without_leaking_another_calendar(
    api_url: str, mcp_url: str, headers: dict[str, str], other_headers: dict[str, str]
) -> None:
    start = datetime(2290, 1, 1, tzinfo=UTC) + timedelta(seconds=uuid4().int % 100_000_000)
    filters = {"start_at": start.isoformat(), "end_at": (start + timedelta(minutes=15)).isoformat()}
    async with (
        connect(mcp_url, headers) as session,
        httpx.AsyncClient(base_url=api_url + "/", headers=headers, trust_env=False) as api,
    ):
        ids = []
        for _ in range(3):
            booked = await call(session, "book_appointment", **filters, timezone="UTC", title="Tie")
            ids.append(booked["id"])
            await call(session, "cancel_appointment", appointment_id=booked["id"])
        query = {**filters, "limit": 1, "status": "cancelled"}
        first = (await api.get("appointments", params=query)).json()
        assert first["next_cursor"]
        second = await call(session, "list_appointments", **query, cursor=first["next_cursor"])
        assert second["next_cursor"]
        end = {**query, "cursor": second["next_cursor"]}
        third = (await api.get("appointments", params=end)).json()
        assert third["next_cursor"] is None
        assert [p["appointments"][0]["id"] for p in (first, second, third)] == sorted(ids)
        assert (await api.get("appointments", params={**end, "offset": 1})).status_code == 422
        outsider = await api.get("appointments", params=end, headers=other_headers)
        assert outsider.json() == {"appointments": [], "next_cursor": None}


async def test_rest_and_mcp_competing_for_one_guest(
    api_url: str,
    mcp_url: str,
    headers: dict[str, str],
    other_headers: dict[str, str],
    user_ids: dict[str, str],
) -> None:
    import asyncio

    start = datetime(2250, 1, 1, tzinfo=UTC) + timedelta(days=uuid4().int % 10_000)
    args = {
        "start_at": start.isoformat(),
        "end_at": (start + timedelta(minutes=30)).isoformat(),
        "title": "One guest, two interfaces",
        "member_ids": [user_ids["Priya"]],
        "timezone": "UTC",
    }
    rest_key, mcp_key = str(uuid4()), str(uuid4())
    async with (
        connect(mcp_url, other_headers) as session,
        httpx.AsyncClient(base_url=api_url + "/", trust_env=False) as api,
    ):
        await session.list_tools()
        rest, mcp = await asyncio.gather(
            api.post("appointments", json=args, headers=headers | {"Idempotency-Key": rest_key}),
            session.call_tool("book_appointment", {**args, "operation_id": mcp_key}),
        )
        assert mcp.structuredContent
        if rest.status_code == 201:
            assert mcp.isError and mcp.structuredContent["error"]["code"] == "conflict"
            winner, loser, losing_key = headers, other_headers, mcp_key
            booked = rest.json()
        else:
            assert rest.status_code == 409 and rest.json()["error"]["code"] == "conflict"
            assert not mcp.isError
            winner, loser, losing_key = other_headers, headers, rest_key
            booked = mcp.structuredContent["data"]
        path = "appointments/" + booked["id"]
        assert (await api.get(path, headers=winner)).json() == booked
        assert (await api.get(f"operations/{losing_key}", headers=loser)).status_code == 404
        cancel = await api.post(
            path + "/cancel", headers=winner | {"Idempotency-Key": str(uuid4())}
        )
        assert cancel.json()["status"] == "cancelled"
