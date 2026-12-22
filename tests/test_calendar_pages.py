"""Conversation-scoped calendar navigation with a stub scheduling service."""

from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock
from uuid import UUID, uuid4

import pytest
from mcp.types import Tool
from pydantic import ValidationError

from app.agent.calendar_pages import cap_calendar_page
from app.agent.client import ToolUnavailable
from app.agent.contracts import verified
from app.agent.demo import DemoProvider
from app.agent.providers import LiveProvider
from app.agent.runtime import Agent
from app.agent.state import ConversationState
from app.agent.turn import QUESTIONS, Action, Turn
from app.schemas import INPUTS, calendar_cursor

NOW = datetime(2030, 5, 6, 9, tzinfo=UTC)
ACTOR = uuid4()
CURSOR = calendar_cursor(NOW, uuid4())


def turn(message, state=None):
    saved = ConversationState.model_validate(state or {}).as_data()
    return Turn(message, [], saved, NOW, ACTOR, uuid4())


def page(first, count, *, more=False):
    meetings = []
    for i in range(first, first + count):
        start = NOW + timedelta(minutes=30 * i)
        meetings.append(
            {
                "id": str(UUID(int=i)),
                "organizer_id": str(ACTOR),
                "title": f"Meeting {i}",
                "status": "scheduled",
                "version": 1,
                "timezone": "UTC",
                "start_at": start.isoformat(),
                "end_at": (start + timedelta(minutes=30)).isoformat(),
                "members": [{"id": str(ACTOR), "name": "Alice", "role": "organizer"}],
            }
        )
    last = meetings[-1]
    cursor = calendar_cursor(datetime.fromisoformat(last["start_at"]), UUID(last["id"]))
    return {"ok": True, "data": {"appointments": meetings, "next_cursor": cursor if more else None}}


def agent(actions, results):
    planner = AsyncMock()
    planner.choose.side_effect = actions
    client = AsyncMock()
    client.discover.return_value = {
        name: Tool(name=name, inputSchema=model.model_json_schema())
        for name, model in INPUTS.items()
    }
    client.call.side_effect = results
    return Agent(planner, client, AsyncMock())


async def test_calendar_paging_keeps_window_and_never_selects_a_lone_last_row():
    pages = [page(1, 10, more=True), page(11, 10, more=True), page(21, 1)]
    runtime = agent([Action("list_appointments")], pages)
    request = turn("List my meetings today")
    first = await runtime.execute(request)
    assert first.count("(scheduled)") == 10 and "Next page" in first
    filters = runtime.client.call.await_args.args[0].arguments
    assert filters["limit"] == 10 and filters["status"] == "scheduled"
    for i, message in enumerate(["Next page", "Please show more!"]):
        request = turn(message, request.state)
        request.now += timedelta(days=1)
        reply = await runtime.execute(request)
        expected = {**filters, "cursor": pages[i]["data"]["next_cursor"]}
        assert runtime.client.call.await_args.args[0] == Action("list_appointments", expected)
    assert "Meeting 21" in reply and "Next page" not in reply
    assert request.state == {}
    assert "no next page" in await runtime.execute(turn("Show more", request.state))
    assert runtime.client.call.await_count == 3
    runtime.provider.choose.assert_awaited_once()


@pytest.mark.parametrize("provider", [DemoProvider, LiveProvider])
@pytest.mark.parametrize("first,count,more", [(1, 2, True), (2, 2, True), (1, 1, False)])
async def test_next_meeting_selects_only_the_first_future_start(provider, first, count, more):
    runtime = agent([], [page(first, count, more=more)])
    runtime.provider = provider()
    request = turn("What’s my next meeting?", {"last_appointment_id": str(uuid4())})
    request.now += timedelta(minutes=45)
    reply = await runtime.execute(request)
    assert runtime.client.call.await_args.args[0] == Action(
        "list_appointments",
        {"limit": 2, "status": "scheduled", "start_at": "2030-05-06T09:45:00Z"},
    )
    assert "Next page" not in reply and "Meeting 1" not in reply and "Meeting 3" not in reply
    if count == 1:
        assert reply == "No matching meetings." and request.state == {}
    else:
        assert "Meeting 2" in reply
        assert request.state == {
            "last_appointment_id": str(UUID(int=2)),
            "last_appointment_version": 1,
        }


async def test_upcoming_meetings_skip_ongoing_and_keep_the_verified_cursor():
    first = page(1, 10, more=True)
    runtime = agent([], [first, page(11, 1)])
    runtime.provider = DemoProvider()
    request = turn("Show my upcoming meetings")
    request.now += timedelta(minutes=45)
    reply = await runtime.execute(request)
    assert "Meeting 1 (scheduled)" not in reply and "Meeting 2 (scheduled)" in reply
    assert reply.count("(scheduled)") == 9 and "Next page" in reply
    assert "last_appointment_id" not in request.state
    assert request.state["calendar_page"]["cursor"] == first["data"]["next_cursor"]
    follow = turn("Show more", request.state)
    assert "Meeting 11" in await runtime.execute(follow)
    assert follow.state == {}


async def test_planner_answer_replaces_offset_with_cursor_and_expires_on_other_message():
    listing = Action("list_appointments", {"limit": 80, "status": "scheduled", "offset": 3})
    result = page(4, 10, more=True)
    runtime = agent([listing, Action("answer"), Action("clarify", {"topic": "intent"})], [result])
    request = turn("Which meetings match?")
    assert "Next page" in await runtime.execute(request)
    assert request.state["calendar_page"] == {
        "status": "scheduled",
        "limit": 10,
        "cursor": result["data"]["next_cursor"],
    }
    other = turn("Something else", request.state)
    await runtime.execute(other)
    assert "calendar_page" not in other.state
    assert "no next page" in await runtime.execute(turn("Next page", other.state))
    runtime.client.call.assert_awaited_once()


async def test_intermediate_search_is_neither_a_selection_nor_a_visible_page():
    result = page(1, 1, more=True)
    target = {"appointment_id": result["data"]["appointments"][0]["id"]}
    actions = [Action("list_appointments", {"limit": 1}), Action("cancel_appointment", target)]
    runtime = agent(actions, [result])
    request = turn("Cancel my meeting")
    assert await runtime.execute(request) == QUESTIONS["appointment"]
    assert "calendar_page" not in request.state and "last_appointment_id" not in request.state
    assert runtime.client.call.await_args.args[0] == actions[0]


@pytest.mark.parametrize("cursor", [CURSOR, "v1." + "f" * 32])
async def test_repeated_or_out_of_range_cursor_cannot_continue(cursor):
    result = page(2, 1)
    result["data"]["next_cursor"] = cursor
    request = turn("Next page", {"calendar_page": {"limit": 1, "cursor": CURSOR}})
    reply = await agent([], [result]).execute(request)
    assert "verify the next page" in reply and request.state == {}


def test_oversized_tool_response_cannot_skip_hidden_meetings():
    with pytest.raises(ToolUnavailable):
        verified(Action("list_appointments", {"limit": 10}), page(1, 11, more=True), ACTOR)


@pytest.mark.parametrize("limit", [None, True, "30", 0, -1, 2.5])
def test_cap_preserves_invalid_inputs_for_validation(limit):
    action = Action("list_appointments", {"limit": limit})
    assert cap_calendar_page(action) == action


@pytest.mark.parametrize(
    "fields",
    [{"limit": 11}, {"cursor": None}, {"cursor": "bad"}, {"offset": 1}, {"operation_id": "x"}],
)
def test_saved_page_must_be_a_bounded_cursor_request(fields):
    with pytest.raises(ValidationError):
        ConversationState.model_validate(
            {"calendar_page": {"limit": 10, "cursor": CURSOR, **fields}}
        )
