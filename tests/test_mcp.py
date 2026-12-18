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
        assert info.serverInfo.name == "Domesly"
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
        cancelled = await call(session, "cancel_appointment", **appointment)
        assert cancelled["status"] == "cancelled"
        events = (await call(session, "appointment_history", **appointment))["events"]
        assert {event["tool"] for event in events} == WRITES
        assert len(events) == len(WRITES)


@pytest.mark.parametrize(
    "name,arguments",
    [
        ("get_appointment", {"appointment_id": "untrusted-text"}),
        ("find_users", {"query": "Sam", "actor_id": "untrusted-text"}),
        ("list_appointments", {"limit": 101}),
        ("list_appointments", {"limit": True}),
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
        assert len((await session.list_tools()).tools) == 13
