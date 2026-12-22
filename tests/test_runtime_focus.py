"""Calendar reads and the meeting and version selected for follow-up requests."""

from datetime import datetime
from uuid import uuid4
from zoneinfo import ZoneInfo

import pytest
from runtime_support import (
    BOOK,
    MEETING,
    REFERENCE,
    Script,
    Stub,
    error,
    ok,
    turn,
)

from app.agent import runtime
from app.agent.demo import DemoProvider
from app.agent.providers import LiveProvider
from app.agent.replies import ERRORS
from app.agent.turn import QUESTIONS, Action
from app.schemas import MUTATIONS


@pytest.mark.parametrize("provider", [DemoProvider, LiveProvider])
@pytest.mark.parametrize(
    "message,start,end",
    [
        ("Show my schedule today", "2030-05-06", "2030-05-07"),
        ("Show today’s schedule", "2030-05-06", "2030-05-07"),
        ("Show my meetings for next week", "2030-05-13", "2030-05-20"),
        ("What’s on my calendar today?", "2030-05-06", "2030-05-07"),
        ("What's my agenda tomorrow?", "2030-05-07", "2030-05-08"),
        ("Please show me my schedule this week", "2030-05-06", "2030-05-13"),
        ("What meetings do I have next week?", "2030-05-13", "2030-05-20"),
    ],
)
async def test_calendar_phrases_use_the_requested_period_without_inference(
    monkeypatch, provider, message, start, end
):
    monkeypatch.delenv("LLM_API_KEY", raising=False)
    client = Stub(ok({"appointments": []}))
    request = turn(message, REFERENCE)
    assert await client.agent(provider()).execute(request) == "No matching meetings."
    assert client.calls == [
        Action(
            "list_appointments",
            {
                "status": "scheduled",
                "limit": 10,
                "start_at": start + "T00:00:00+05:30",
                "end_at": end + "T00:00:00+05:30",
            },
        )
    ]
    assert not request.state


@pytest.mark.parametrize(
    "message",
    ["What happens if I cancel it?", "Show all plans for next Tuesday", "Who can move it?"],
)
async def test_unrecognized_read_request_cannot_become_an_edit(message):
    planner = Script(Action("cancel_appointment", {"appointment_id": MEETING["id"]}))
    client = Stub()
    request = turn(message, REFERENCE)
    assert await client.agent(planner).execute(request) == ERRORS["invalid"]
    assert MUTATIONS.isdisjoint(planner.choose.await_args.args[1])
    assert not client.calls and "pending_action" not in request.state


async def test_recognized_calendar_read_uses_local_dates_across_a_23_hour_day():
    client = Stub(ok({"appointments": [MEETING]}))
    request = turn("List my appointments tomorrow.")
    request.now = datetime(2030, 3, 9, 9, tzinfo=ZoneInfo("America/New_York"))
    planner = Script(Action("list_appointments", {"start_at": "tomorrow"}))
    reply = await client.agent(planner).execute(request)
    assert MEETING["id"] in reply and request.state == REFERENCE
    assert client.calls[0].arguments == {
        "status": "scheduled",
        "limit": 10,
        "start_at": "2030-03-10T00:00:00-05:00",
        "end_at": "2030-03-11T00:00:00-04:00",
    }


async def test_list_multiple_clears_stale_reference():
    client = Stub(ok({"appointments": [MEETING, {**MEETING, "id": str(uuid4())}]}))
    request = turn("List my meetings.", REFERENCE)
    assert MEETING["id"] in await client.agent().execute(request)
    assert not request.state.get("last_appointment_id")


@pytest.mark.parametrize(
    "arguments, meetings",
    [
        ({}, [MEETING, {**MEETING, "id": str(uuid4())}]),
        ({"limit": 1}, [MEETING]),
        ({"offset": 3}, [MEETING]),
    ],
)
async def test_ambiguous_list_cannot_be_used_to_choose_a_mutation(arguments, meetings):
    client = Stub(ok({"appointments": meetings}))
    model = Script(
        Action("list_appointments", arguments),
        Action("cancel_appointment", {"appointment_id": MEETING["id"]}),
    )
    request = turn("Cancel my meeting.", REFERENCE)
    assert await client.agent(model).execute(request) == QUESTIONS["appointment"]
    assert len(client.calls) == 1 and "pending_action" not in request.state


@pytest.mark.parametrize("message", ["Show it", "Meeting details", "Show history"])
async def test_no_selected_meeting_requires_clarification_before_detail_read(message):
    client = Stub()
    planner = Script()
    assert await client.agent(planner).execute(turn(message)) == QUESTIONS["appointment"]
    planner.choose.assert_not_awaited()
    client.call.assert_not_awaited()


@pytest.mark.parametrize(
    "message,tool",
    [
        ("Show it", "get_appointment"),
        ("Show the appointment", "get_appointment"),
        (f"Show meeting {MEETING['id']}", "get_appointment"),
        ("Show its history", "appointment_history"),
        (f"Show the history of {MEETING['id']}", "appointment_history"),
    ],
)
async def test_detail_reads_cannot_propose_a_cancellation(message, tool):
    ref = {"appointment_id": MEETING["id"]}
    planner = Script(Action("cancel_appointment", ref))
    client = Stub(ok(MEETING if tool == "get_appointment" else {"events": []}))
    request = turn(message, REFERENCE)
    reply = await client.agent(planner).execute(request)
    assert MEETING["id"] in reply
    assert "pending_action" not in request.state
    assert set(planner.choose.await_args.args[1]) == {tool}
    assert client.calls == [Action(tool, ref)]
    planner.choose.assert_awaited_once()


@pytest.mark.parametrize(
    "message, tool", [("Show it", "get_appointment"), ("Who is attending?", "list_meeting_members")]
)
async def test_verified_read_needs_no_inference(message, tool):
    client = Stub(ok(MEETING if tool == "get_appointment" else {"members": MEETING["members"]}))
    result = await client.agent(LiveProvider()).execute(turn(message, REFERENCE))
    assert "Rahul" in result
    assert client.calls == [Action(tool, {"appointment_id": MEETING["id"]})]


async def test_reading_another_meetings_history_replaces_focus_before_cancellation():
    other = {**MEETING, "id": str(uuid4())}
    client = Stub(ok({"events": []}), ok(other))
    ref = {"appointment_id": other["id"]}
    request = turn(f"Show the history of {other['id']}", REFERENCE)
    history = Script(Action("appointment_history", ref), Action("answer"))
    reply = await client.agent(history).execute(request)
    assert other["id"] in reply and request.state == {"last_appointment_id": other["id"]}
    follow = turn("Cancel it.", request.state)
    preview = await client.agent().execute(follow)
    assert other["id"] in preview and MEETING["id"] not in preview
    assert client.calls == [Action("appointment_history", ref), Action("get_appointment", ref)]
    assert follow.state["pending_action"]["arguments"]["appointment_id"] == other["id"]


@pytest.mark.parametrize(
    "message, results",
    [
        (BOOK, [ok({"available": False})]),
        (BOOK, [ok({"available": True}), error("conflict")]),
        (BOOK, [ok({"available": True}), TimeoutError(), error("not_found")]),
        ("Book a meeting.", []),
        (f"Show {uuid4()}", [error("not_found")]),
    ],
)
async def test_failed_reference_change_does_not_redirect_next_mutation(message, results):
    client = Stub(*results)
    attempt = turn(message, REFERENCE)
    if any(isinstance(item, TimeoutError) for item in results):
        with pytest.raises(runtime.UnknownOutcome):
            await client.agent().execute(attempt)
    else:
        await client.agent().execute(attempt)
    assert "last_appointment_id" not in attempt.state
    assert (
        await client.agent().execute(turn("Add Priya.", attempt.state)) == QUESTIONS["appointment"]
    )
    assert not any(call.name == "add_meeting_member" for call in client.calls)


@pytest.mark.parametrize("message", ["Cancel it.", "Remove Rahul."])
async def test_reference_cannot_be_replaced_by_a_filtered_search(message):
    client = Stub()
    request = turn(message, REFERENCE)
    planner = Script(Action("list_appointments", {"status": "scheduled"}))
    assert await client.agent(planner).execute(request) == QUESTIONS["appointment"]
    assert "pending_action" not in request.state and not client.calls


async def test_explicit_meeting_supersedes_a_different_saved_reference():
    client = Stub()
    request = turn(f"Cancel {uuid4()}", REFERENCE)
    planner = Script(Action("cancel_appointment", {"appointment_id": MEETING["id"]}))
    assert await client.agent(planner).execute(request) == QUESTIONS["appointment"]
    assert not client.calls and "pending_action" not in request.state


async def test_legacy_selection_needs_review_before_an_automatic_edit():
    legacy = {"last_appointment_id": MEETING["id"]}
    client = Stub(ok(MEETING))
    request = turn("Move it to 11 AM", legacy)
    assert "Reply yes or no" in await client.agent().execute(request)
    assert request.state["pending_action"]["arguments"]["expected_version"] == 4
    assert [call.name for call in client.calls] == ["get_appointment"]


async def test_legacy_selection_shows_current_meeting_before_clock_clarification():
    legacy = {"last_appointment_id": MEETING["id"]}
    client = Stub(ok(MEETING))
    request = turn("Move it tomorrow", legacy)
    reply = await client.agent().execute(request)
    assert MEETING["id"] in reply and "10:00 AM" in reply and QUESTIONS["date_time"] in reply
    assert request.state["move_draft"]["version"] == MEETING["version"]


async def test_explicit_refresh_updates_version_and_roster_only_preserves_it():
    updated = {**MEETING, "version": 6}
    client = Stub(ok(updated), ok({"members": updated["members"]}), ok(updated), error("conflict"))
    refresh = turn("Show it", REFERENCE)
    await client.agent().execute(refresh)
    assert refresh.state["last_appointment_version"] == 6
    roster = turn("Who is attending?", refresh.state)
    await client.agent().execute(roster)
    assert roster.state == refresh.state
    await client.agent().execute(turn("Move it to 11 AM", roster.state))
    assert client.calls[-1].arguments["expected_version"] == 6


@pytest.mark.parametrize("message", ["Add Priya", "Cancel it"])
async def test_internal_read_cannot_replace_the_version_the_user_saw(message):
    req = turn(message, REFERENCE)
    client = Stub(ok({**MEETING, "version": 5}))
    planner = Script(Action("get_appointment", {"appointment_id": MEETING["id"]}))
    assert await client.agent(planner).execute(req) == ERRORS["version_conflict"]
    assert len(client.calls) == 1 and "pending_action" not in req.state
