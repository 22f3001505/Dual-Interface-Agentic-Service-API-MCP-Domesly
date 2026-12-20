"""Clarifications must preserve the selected meeting, date, zone and original deadline."""

from datetime import datetime, timedelta
from unittest.mock import AsyncMock
from uuid import uuid4
from zoneinfo import ZoneInfo

import pytest
from mcp.types import Tool

from app.agent.demo import DemoProvider
from app.agent.providers import QUESTIONS, Turn
from app.agent.runtime import Agent
from app.agent.state import ConversationState
from app.schemas import INPUTS

ACTOR = uuid4()
NOW = datetime(2030, 5, 6, 23, 59, tzinfo=ZoneInfo("Asia/Kolkata"))
MEETING = {
    "id": str(uuid4()),
    "organizer_id": str(ACTOR),
    "title": "Review",
    "status": "scheduled",
    "version": 4,
    "timezone": "America/Los_Angeles",
    "start_at": "2030-05-10T10:00:00-07:00",
    "end_at": "2030-05-10T10:45:00-07:00",
    "members": [{"id": str(ACTOR), "name": "Alice", "role": "organizer"}],
}
FOCUS = {"last_appointment_id": MEETING["id"], "last_appointment_version": MEETING["version"]}


@pytest.fixture
def client():
    tools = AsyncMock()
    tools.discover.return_value = {
        name: Tool(name=name, inputSchema=INPUTS[name].model_json_schema())
        for name in ("get_appointment", "reschedule_appointment")
    }
    tools.call.return_value = {"ok": True, "data": MEETING}
    return tools


async def ask(client, message, state, seconds=0):
    saved = ConversationState.model_validate(state).as_data()
    turn = Turn(message, [], saved, NOW + timedelta(seconds=seconds), ACTOR, uuid4())
    reply = await Agent(DemoProvider(), client, AsyncMock()).execute(turn)
    return reply, turn.state


@pytest.mark.parametrize(
    "messages, start",
    [
        (["Move it tomorrow", "Move it to 11 AM"], "2030-05-06T22:30:00-07:00"),
        (["Move it tomorrow", "Reschedule the meeting to 11", "AM"], "2030-05-06T22:30:00-07:00"),
        (["Move it to 11", "Tomorrow", "AM"], "2030-05-07T22:30:00-07:00"),
        (["Move it tomorrow", "Move it to 2030-05-09 at 11 AM"], "2030-05-08T22:30:00-07:00"),
        (["Move it", "Move it to 11:15"], "2030-05-10T11:15:00-07:00"),
    ],
)
async def test_repeated_move_preserves_or_replaces_the_requested_day(client, messages, start):
    moved = {
        **MEETING,
        "version": 5,
        "start_at": start,
        "end_at": (datetime.fromisoformat(start) + timedelta(minutes=45)).isoformat(),
    }
    results = [MEETING] * len(messages) + [moved]
    client.call.side_effect = [{"ok": True, "data": item} for item in results]
    state = FOCUS
    for i, message in enumerate(messages):
        reply, state = await ask(client, message, state, 90 * i)
    assert "Meeting rescheduled" in reply
    call = client.call.await_args.args[0]
    assert call.name == "reschedule_appointment"
    assert call.arguments["appointment_id"] == MEETING["id"]
    assert call.arguments["expected_version"] == MEETING["version"]
    for key in ("timezone", "start_at", "end_at"):
        assert call.arguments[key] == moved[key]


@pytest.mark.parametrize("scenario", ["expiry", "other_meeting", "other_version", "concurrent"])
async def test_repeated_move_cannot_refresh_or_retarget_the_draft(client, scenario):
    _, state = await ask(client, "Move it", FOCUS)
    deadline = state["move_draft"]["expires"]
    _, state = await ask(client, "Move it tomorrow", state, 240)
    assert state["move_draft"]["expires"] == deadline
    if scenario == "other_meeting":
        state.update(FOCUS, last_appointment_id=str(uuid4()))
    elif scenario == "other_version":
        state.update(FOCUS, last_appointment_version=5)
    elif scenario == "concurrent":
        client.call.return_value = {"ok": True, "data": {**MEETING, "version": 5}}
    reply, state = await ask(
        client, "Move it to 11 AM", state, 300 if scenario == "expiry" else 250
    )
    assert reply == QUESTIONS["appointment"]
    assert "move_draft" not in state and "pending_action" not in state
    assert all(call.args[0].name == "get_appointment" for call in client.call.await_args_list)


async def test_invalid_date_cannot_revert_to_the_meetings_day(client):
    _, state = await ask(client, "Move it to 2030-02-30", FOCUS)
    reply, state = await ask(client, "Move it to 11 AM", state)
    assert reply == QUESTIONS["date_time"]
    assert client.call.await_count == 1
    assert "pending_action" not in state
