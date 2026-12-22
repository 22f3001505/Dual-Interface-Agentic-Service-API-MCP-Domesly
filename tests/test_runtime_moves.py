"""Rescheduling across time zones, clarifications and version changes."""

from datetime import datetime, timedelta

import pytest
from runtime_support import MEETING, NOW, RAHUL, REFERENCE, ZONE, Script, Stub, error, ok, turn

from app.agent.state import ConversationState
from app.agent.turn import QUESTIONS, Action


@pytest.mark.parametrize("time", ["tomorrow at 5 PM", "5 PM tomorrow"])
async def test_connected_booking_followups_keep_the_same_meeting_and_duration(time):
    moved = {
        **MEETING,
        "start_at": "2030-05-07T17:00:00+05:30",
        "end_at": "2030-05-07T17:30:00+05:30",
        "version": 5,
    }
    client = Stub(
        ok({"users": [RAHUL]}),
        ok({"available": True}),
        ok(MEETING),
        ok(MEETING),
        ok(moved),
        ok({"members": MEETING["members"]}),
        ok(moved),
        ok({**moved, "version": 6, "status": "cancelled"}),
    )
    booking = turn("Book a meeting with Rahul tomorrow at 10 AM for 30 minutes.")
    assert "Meeting booked" in await client.agent().execute(booking)
    move = turn(f"Move it to {time}", booking.state)
    assert "05:00 PM–05:30 PM" in await client.agent().execute(move)
    roster = turn("Who’s attending?", move.state)
    assert "Rahul" in await client.agent().execute(roster)
    cancel = turn("Cancel it", roster.state)
    assert "Reply yes or no" in await client.agent().execute(cancel)
    assert cancel.state["pending_action"]["arguments"] == {
        "appointment_id": moved["id"],
        "expected_version": moved["version"],
    }
    assert "Meeting cancelled" in await client.agent().execute(turn("Yes", cancel.state))
    assert [call.name for call in client.calls] == [
        "find_users",
        "check_availability",
        "book_appointment",
        "get_appointment",
        "reschedule_appointment",
        "list_meeting_members",
        "get_appointment",
        "cancel_appointment",
    ]


async def test_offline_move_preserves_duration():
    client = Stub(ok(MEETING), error("conflict"))
    await client.agent().execute(turn("Move it to 11 AM.", REFERENCE))
    move = client.calls[-1]
    assert move.name == "reschedule_appointment"
    assert move.arguments["start_at"] == "2030-05-07T11:00:00+05:30"
    assert move.arguments["end_at"] == "2030-05-07T11:30:00+05:30"


@pytest.mark.parametrize(
    "prompt, reply, expected",
    [
        ("Move it to tomorrow at 11 AM", None, "2030-05-06T22:30:00-07:00"),
        ("Please reschedule it for 11 AM tomorrow.", None, "2030-05-06T22:30:00-07:00"),
        ("Move it to 2030-05-07 at 11 AM", None, "2030-05-06T22:30:00-07:00"),
        ("Move it to tomorrow", "11 AM", "2030-05-06T22:30:00-07:00"),
        ("Move it to tomorrow at 11", "AM", "2030-05-06T22:30:00-07:00"),
        ("Move it to 11 AM", None, "2030-05-10T11:00:00-07:00"),
        ("Move it to 11", "AM", "2030-05-10T11:00:00-07:00"),
        ("Move it to 3:30", "PM", "2030-05-10T15:30:00-07:00"),
    ],
)
async def test_move_between_conversation_and_meeting_zones(prompt, reply, expected):
    meeting = {
        **MEETING,
        "timezone": "America/Los_Angeles",
        "start_at": "2030-05-10T10:00:00-07:00",
        "end_at": "2030-05-10T10:45:00-07:00",
    }
    # 09:00 on May 6 in Kolkata is still May 5 in Los Angeles.
    request = turn(prompt, REFERENCE)
    if reply:
        # A later reply crossing midnight must preserve the requested date.
        before_midnight = NOW.replace(hour=23, minute=59)
        request.now = before_midnight
        await Stub(ok(meeting)).agent().execute(request)
        saved = ConversationState.model_validate(request.state).as_data()
        request = turn(reply, saved)
        request.now = before_midnight + timedelta(minutes=2)
    client = Stub(ok(meeting), error("conflict"))
    await client.agent().execute(request)
    move = client.calls[-1]
    assert move.name == "reschedule_appointment"
    assert move.arguments["timezone"] == meeting["timezone"]
    assert move.arguments["start_at"] == expected
    end = datetime.fromisoformat(expected) + timedelta(minutes=45)
    assert move.arguments["end_at"] == end.isoformat()


@pytest.mark.parametrize(
    "prompt, reply, topic",
    [
        ("Move it to eleven.", "AM", "clock_period"),
        ("Move it to tomorrow.", "11 AM", "date_time"),
        ("Reschedule the meeting", "Tomorrow at 11 AM", "date_time"),
    ],
)
async def test_move_clarification_rechecks_original_target(prompt, reply, topic):
    moved = {
        **MEETING,
        "start_at": "2030-05-07T11:00:00+05:30",
        "end_at": "2030-05-07T11:30:00+05:30",
        "version": 5,
    }
    client = Stub(ok(MEETING), ok(MEETING), ok(moved))
    request = turn(prompt, REFERENCE)
    assert await client.agent().execute(request) == QUESTIONS[topic]
    assert "last_appointment_id" not in request.state
    followup = turn(reply, request.state)
    assert "Meeting rescheduled" in await client.agent().execute(followup)
    assert [a.name for a in client.calls] == [
        "get_appointment",
        "get_appointment",
        "reschedule_appointment",
    ]
    assert client.calls[-1].arguments["expected_version"] == MEETING["version"]
    assert followup.state == {**REFERENCE, "last_appointment_version": moved["version"]}


@pytest.mark.parametrize("reply", ["11 AM", "AM"])
async def test_legacy_move_draft_requires_a_complete_local_date_and_time(reply):
    legacy = ConversationState.model_validate(
        {
            "clarification": "clock_period",
            "move_draft": {
                "id": MEETING["id"],
                "version": MEETING["version"],
                "day": "2030-05-09",
                "hour": "11",
                "expires": NOW.timestamp() + 300,
            },
        }
    )
    moved = {
        **MEETING,
        "version": 5,
        "start_at": "2030-05-09T11:00:00+05:30",
        "end_at": "2030-05-09T11:30:00+05:30",
    }
    client = Stub(ok(MEETING), ok(moved))
    request = turn(reply, legacy.as_data())
    assert await client.agent().execute(request) == QUESTIONS["date_time"]
    assert not client.calls
    complete = turn(
        "2030-05-09 at 11 AM", ConversationState.model_validate(request.state).as_data()
    )
    assert "Meeting rescheduled" in await client.agent().execute(complete)
    assert client.calls[-1].arguments["start_at"] == moved["start_at"]
    assert client.calls[-1].arguments["expected_version"] == MEETING["version"]


@pytest.mark.parametrize("scenario", ["expired", "changed", "unrelated", "unavailable"])
async def test_move_cannot_resume_against_stale_or_unrelated_meeting(scenario):
    second = error("not_found") if scenario == "unavailable" else ok({**MEETING, "version": 5})
    client = Stub(ok(MEETING), second)
    request = turn("Move it to tomorrow at 11.", REFERENCE)
    assert await client.agent().execute(request) == QUESTIONS["clock_period"]
    followup = turn("Cancel it" if scenario == "unrelated" else "AM", request.state)
    if scenario == "expired":
        followup.now += timedelta(minutes=6)
    await client.agent().execute(followup)
    assert "move_draft" not in followup.state
    assert "last_appointment_id" not in followup.state
    assert "pending_action" not in followup.state
    assert all(call.name == "get_appointment" for call in client.calls)
    assert len(client.calls) == (2 if scenario in {"changed", "unavailable"} else 1)


@pytest.mark.parametrize("changed", [False, True])
async def test_live_clock_answer_rechecks_target_and_version_before_a_preview(changed):
    provider = Script(
        Action("get_appointment", {"appointment_id": MEETING["id"]}),
        Action("clarify", {"topic": "clock_period"}),
    )
    client = Stub(ok(MEETING), ok({**MEETING, "version": MEETING["version"] + int(changed)}))
    first = turn("Move it to eleven.", REFERENCE)
    assert await client.agent(provider).execute(first) == QUESTIONS["clock_period"]
    second = turn("AM", first.state)
    reply = await client.agent(provider).execute(second)
    assert [a.name for a in client.calls] == ["get_appointment", "get_appointment"]
    if changed:
        assert reply == QUESTIONS["appointment"] and "pending_action" not in second.state
    else:
        assert "11:00 AM" in reply
        assert second.state["pending_action"]["arguments"]["expected_version"] == MEETING["version"]


@pytest.mark.parametrize(
    "mistake",
    [
        Action("cancel_appointment", {"appointment_id": MEETING["id"]}),
        Action(
            "reschedule_appointment",
            {
                "appointment_id": MEETING["id"],
                "start_at": "2030-05-07T12:00:00+05:30",
                "end_at": "2030-05-07T13:00:00+05:30",
                "timezone": ZONE,
            },
        ),
    ],
)
async def test_explicit_move_uses_requested_clock_and_original_duration(mistake):
    client = Stub(ok(MEETING))
    request = turn("Move it to 11 AM.", REFERENCE)
    planner = Script(mistake)
    reply = await client.agent(planner).execute(request)
    assert "11:00 AM–11:30 AM" in reply
    pending = request.state["pending_action"]
    assert pending["name"] == "reschedule_appointment"
    assert pending["arguments"]["expected_version"] == MEETING["version"]
    assert pending["arguments"]["appointment_id"] == MEETING["id"]
    assert [a.name for a in client.calls] == ["get_appointment"]
    planner.choose.assert_not_awaited()


async def test_live_move_preview_shows_original_time_and_both_dates_of_an_overnight_move():
    changes = {
        "appointment_id": MEETING["id"],
        "start_at": "2030-05-08T23:45:00+05:30",
        "end_at": "2030-05-09T00:15:00+05:30",
        "timezone": ZONE,
    }
    planner = Script(Action("reschedule_appointment", changes))
    client = Stub(ok(MEETING))
    request = turn("Move this meeting to tomorrow night", REFERENCE)
    proposal = await client.agent(planner).execute(request)
    assert "2030-05-07 10:00 AM" in proposal and MEETING["id"] in proposal
    assert "2030-05-08 11:45 PM–2030-05-09 12:15 AM" in proposal
    assert len(client.calls) == 1


async def test_invalid_minute_prompts_for_complete_time_without_losing_the_conversation():
    request = turn("Move it to 3:75", REFERENCE)
    client = Stub(ok(MEETING))
    assert await client.agent().execute(request) == QUESTIONS["date_time"]
    assert [call.name for call in client.calls] == ["get_appointment"]
    assert ConversationState.model_validate(request.state).move_draft.minute is None


@pytest.mark.parametrize("minute", ["٣٠", "３０", "０５"])
async def test_localized_clock_survives_move_clarification_and_preview(minute):
    client = Stub(ok(MEETING), ok(MEETING))
    planner = Script()
    first = turn(f"Move it to 3:{minute}", REFERENCE)
    assert await client.agent(planner).execute(first) == QUESTIONS["clock_period"]
    saved = ConversationState.model_validate(first.state).as_data()
    clock = f"15:{int(minute):02d}"
    second = turn("PM", saved)
    await client.agent(planner).execute(second)
    change = second.state["pending_action"]
    assert change["name"] == "reschedule_appointment"
    assert change["arguments"]["start_at"] == f"2030-05-07T{clock}:00+05:30"
    assert [call.name for call in client.calls] == ["get_appointment", "get_appointment"]
