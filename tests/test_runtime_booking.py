"""Booking requests, scheduling drafts, time zones and proposal previews."""

from datetime import timedelta
from uuid import uuid4
from zoneinfo import ZoneInfo

import pytest
from runtime_support import (
    BOOK,
    MEETING,
    NOW,
    PERSONAL,
    RAHUL,
    REFERENCE,
    ZONE,
    Script,
    Stub,
    ok,
    turn,
)

from app.agent.state import ConversationState
from app.agent.turn import QUESTIONS, Action


@pytest.mark.parametrize(
    "prompt,title",
    [
        ("Schedule a 30-minute call with Rahul tomorrow at 10 AM.", "Meeting"),
        ("Book with Rahul tomorrow at 10 AM.", "Meeting"),
        ("Book a meeting with Rahul at 10 AM tomorrow.", "Meeting"),
        ("Book a meeting with Rahul at 10:00 tomorrow.", "Meeting"),
        ("Book a meeting titled Roadmap with Rahul tomorrow at 10 AM.", "Roadmap"),
        ("Book a meeting titled Product Review with Rahul tomorrow at 10 AM.", "Product Review"),
        (
            'Book a meeting titled "Roadmap if free" with Rahul tomorrow at 10 AM.',
            "Roadmap if free",
        ),
        (
            'Book a call titled "Invite Priya: Planning" with Rahul tomorrow at 10 AM.',
            "Invite Priya: Planning",
        ),
        (
            'Could you book a call titled "Go To Market" with Rahul tomorrow at ten AM?',
            "Go To Market",
        ),
    ],
)
async def test_common_booking_intents_reach_the_same_tools(prompt, title):
    client = Stub(ok({"users": [RAHUL]}), ok({"available": True}), ok({**MEETING, "title": title}))
    reply = await client.agent().execute(turn(prompt))
    assert "Meeting booked" in reply
    assert [call.name for call in client.calls] == [
        "find_users",
        "check_availability",
        "book_appointment",
    ]
    assert client.calls[-1].arguments["title"] == title
    assert client.calls[-1].arguments["end_at"] == MEETING["end_at"]


@pytest.mark.parametrize(
    "prompt",
    [
        "Book a meeting titled Roadmap with Rahul and Priya and Bob tomorrow at 10 AM",
        "Book a call titled Review with Rahul & Priya tomorrow at 10 AM",
        "Book a call titled Review for 45 minutes tomorrow at 10 AM",
        "Book a meeting titled Roadmap with: Rahul, Priya tomorrow at 10 AM",
        "Book a meeting titled Roadmap,with Rahul tomorrow at 10 AM",
        "Book a meeting titled Roadmap w/ Rahul tomorrow at 10 AM",
        "Book a meeting titled Planning invite Rahul on 2032-09-12 at 10 AM",
        "Book a meeting titled Planning inviting Ben tomorrow at 10 AM",
        "Book a meeting titled Roadmap Rahul tomorrow at 10 AM",
        "Book a meeting titled Roadmap if free tomorrow at 10 AM",
        "Book a meeting titled Roadmap unless busy tomorrow at 10 AM",
        "Book a meeting titled Design or Strategy tomorrow at 10 AM",
    ],
)
async def test_unsupported_clauses_cannot_be_swallowed_by_the_title(prompt):
    client = Stub()
    request = turn(prompt, REFERENCE)
    assert await client.agent().execute(request) == QUESTIONS["intent"]
    assert not client.calls and "booking_draft" not in request.state


async def test_ambiguous_condition_in_title_cannot_be_overridden_by_the_planner():
    request = turn("Book a meeting titled Roadmap only if free tomorrow at 10 AM")
    planner = Script()
    client = Stub()
    assert await client.agent(planner).execute(request) == QUESTIONS["intent"]
    planner.choose.assert_not_awaited()
    assert not client.calls and "pending_action" not in request.state


@pytest.mark.parametrize(
    "prompt",
    [
        "Book a meeting with Rahul tomorrow at 10 AM for one hour.",
        "Book a meeting tomorrow at 10 AM with Rahul for an hour.",
        "Schedule a one-hour meeting with Rahul tomorrow at 10 AM.",
    ],
)
async def test_hour_duration_and_separate_member_changes(prompt):
    meeting = {**MEETING, "end_at": "2030-05-07T11:00:00+05:30"}
    client = Stub(ok({"users": [RAHUL]}), ok({"available": True}), ok(meeting))
    first = turn(prompt)
    assert "Meeting booked" in await client.agent().execute(first)
    assert client.calls[-1].arguments["end_at"] == meeting["end_at"]
    second = turn("Add Rahul and Priya.", first.state)
    assert await client.agent().execute(second) == QUESTIONS["member_change"]
    assert len(client.calls) == 3 and second.state["last_appointment_id"] == MEETING["id"]


@pytest.mark.parametrize(
    "request_text, clarification",
    [
        ("Book a meeting tomorrow.", "10 AM"),
        ("Book a meeting at 10 AM.", "Tomorrow"),
        ("Book a meeting tomorrow for 30 minutes.", "10 AM"),
    ],
)
async def test_missing_date_or_time_followup(request_text, clarification):
    client = Stub(ok({"available": True}), ok(PERSONAL))
    first = turn(request_text)
    assert await client.agent().execute(first) == QUESTIONS["date_time"]
    second = turn(clarification, first.state)
    second.history = [{"role": "user", "content": request_text}]
    assert "booked" in await client.agent().execute(second)
    assert second.state == REFERENCE


async def test_booking_draft_survives_separate_date_and_time_without_history():
    client = Stub(ok({"users": [RAHUL]}), ok({"available": True}), ok(MEETING))
    initial = turn("Book a meeting with Rahul.")
    initial.now = NOW.replace(hour=23, minute=58)
    assert await client.agent().execute(initial) == QUESTIONS["date_time"]
    day = turn("Tomorrow", initial.state.copy())
    day.now = initial.now + timedelta(minutes=1)
    assert await client.agent().execute(day) == QUESTIONS["date_time"]
    clock = turn("10 AM", day.state.copy())
    clock.now = day.now + timedelta(minutes=2)
    assert "booked" in await client.agent().execute(clock)
    assert [call.name for call in client.calls] == [
        "find_users",
        "check_availability",
        "book_appointment",
    ]
    assert clock.state == REFERENCE


async def test_spoken_clock_preserves_booking_draft_for_am_pm_clarification():
    client = Stub(ok({"users": [RAHUL]}), ok({"available": True}), ok(MEETING))
    first = turn("Can you pencil in half an hour with Rahul tomorrow at ten?")
    assert await client.agent().execute(first) == QUESTIONS["clock_period"]
    assert not client.calls
    follow_up = turn("AM", first.state)
    assert "Meeting booked" in await client.agent().execute(follow_up)
    assert client.calls[-1].arguments["start_at"] == MEETING["start_at"]


async def test_titled_booking_keeps_both_guests_on_a_followup():
    priya = {"id": str(uuid4()), "name": "Priya", "timezone": ZONE}
    client = Stub(ok({"users": [RAHUL]}), ok({"users": [priya]}), ok({"available": False}))
    first = turn("Book a meeting titled Roadmap with Rahul, Priya tomorrow.")
    assert await client.agent().execute(first) == QUESTIONS["date_time"]
    assert "unavailable" in await client.agent().execute(turn("10 AM", first.state))
    check = client.calls[-1]
    assert check.name == "check_availability"
    assert check.arguments["member_ids"] == [RAHUL["id"], priya["id"]]


@pytest.mark.parametrize("delay", [300, 86400, None])
@pytest.mark.parametrize(
    "prompt,reply",
    [
        ("Book a meeting with Bob tomorrow at 10 AM", "Rahul"),
        ("Book a meeting tomorrow", "10 AM"),
        ("Is Rahul free tomorrow?", "10 AM"),
    ],
)
async def test_expired_schedule_draft_cannot_be_resumed(prompt, reply, delay):
    first = turn(prompt)
    client = Stub(ok({"users": []}))
    await client.agent().execute(first)
    saved = ConversationState.model_validate(first.state).as_data()
    assert saved["schedule_expires"] == NOW.timestamp() + 300
    if delay is None:
        saved.pop("schedule_expires")
    follow = turn(reply, saved)
    follow.now += timedelta(seconds=delay or 10)
    client = Stub()
    assert await client.agent().execute(follow) == QUESTIONS["intent"]
    assert not client.calls and "pending_action" not in follow.state
    assert "schedule_expires" not in follow.state


async def test_schedule_clarification_does_not_extend_deadline():
    client = Stub()
    start = turn("Book a call with Rahul")
    await client.agent().execute(start)
    follow = turn("Tomorrow", start.state)
    follow.now += timedelta(seconds=299)
    assert await client.agent().execute(follow) == QUESTIONS["date_time"]
    assert follow.state["schedule_expires"] == start.state["schedule_expires"]
    last = turn("10 AM", follow.state)
    last.now += timedelta(seconds=301)
    assert await client.agent().execute(last) == QUESTIONS["intent"]
    assert not client.calls


@pytest.mark.parametrize("day", ["2030-03-10 at 2:30 AM", "2030-11-03 at 1:30 AM"])
async def test_dst_requires_clarification(day):
    request = turn(f"Book a meeting on {day}.")
    request.now = NOW.astimezone(ZoneInfo("America/New_York"))
    assert await Stub().agent().execute(request) == QUESTIONS["time_zone"]


async def test_dst_gap_booking_can_resume_with_a_different_hour():
    first = turn("Book a meeting on 2030-03-10 at 2:30 AM.")
    first.now = NOW.astimezone(ZoneInfo("America/New_York"))
    client = Stub(ok({"available": False}))
    assert await client.agent().execute(first) == QUESTIONS["time_zone"]
    reply = turn("3:30 AM", first.state)
    reply.now = first.now
    assert "unavailable" in await client.agent().execute(reply)
    assert client.calls[-1].arguments["start_at"] == "2030-03-10T03:30:00-04:00"


async def test_preview_distinguishes_dst_fold_and_subminute_booking():
    window = {
        "start_at": "2030-11-03T01:30:10-04:00",
        "end_at": "2030-11-03T01:30:10.500000-05:00",
        "timezone": "America/New_York",
    }
    planner = Script(Action("book_appointment", {**window, "title": "Meeting"}))
    client = Stub(ok({"available": True}))
    request = turn("Book my meeting on the clock change")
    proposal = await client.agent(planner).execute(request)
    assert "01:30:10 AM UTC-0400" in proposal and "01:30:10.500000 AM UTC-0500" in proposal
    assert "pending_action" in request.state


async def test_unavailable_slot_terminates_before_mutation():
    client = Stub(ok({"available": False}))
    assert "unavailable" in await client.agent().execute(turn(BOOK))
    assert len(client.calls) == 1


@pytest.mark.parametrize("scenario", ["skipped", "wrong_time", "wrong_guests", "busy"])
async def test_live_planner_must_check_the_actual_booking_before_proposal(scenario):
    window = {k: MEETING[k] for k in ("start_at", "end_at", "timezone")}
    steps = [Action("find_users", {"query": "Rahul"})]
    results = [ok({"users": [RAHUL]})]
    wanted = {**window, "member_ids": [RAHUL["id"]]}
    if scenario != "skipped":
        checked = dict(wanted)
        if scenario == "wrong_time":
            checked["end_at"] = "2030-05-07T10:45:00+05:30"
        if scenario == "wrong_guests":
            checked.pop("member_ids")
        steps.append(Action("check_availability", checked))
        results.append(ok({"available": scenario != "busy"}))
    if scenario != "busy":
        results.append(ok({"available": False}))
    client = Stub(*results)
    planner = Script(*steps, Action("book_appointment", {**wanted, "title": "Meeting"}))
    request = turn("Book a call with Rahul tomorrow at 10 AM", REFERENCE)
    assert "unavailable" in await client.agent(planner).execute(request)
    assert client.calls[-1] == Action("check_availability", wanted)
    assert "pending_action" not in request.state and "last_appointment_id" not in request.state
    assert len(client.calls) == len(results)


async def test_live_preview_preserves_literal_requested_title():
    window = {k: MEETING[k] for k in ("start_at", "end_at", "timezone")}
    planner = Script(Action("book_appointment", {**window, "title": "Other"}))
    client = Stub(ok({"available": True}))
    request = turn("Book a meeting titled Budget tomorrow at 10 AM")
    reply = await client.agent(planner).execute(request)
    assert "Budget" in reply and "Other" not in reply
    assert request.state["pending_action"]["arguments"]["title"] == "Budget"


async def test_quoted_title_preserves_internal_spaces_after_clarification():
    title = "Sales   sync"
    first = turn(f'Please   book a meeting titled "{title}"   tomorrow.')
    assert await Stub().agent().execute(first) == QUESTIONS["date_time"]
    second = turn("10 AM", ConversationState.model_validate(first.state).as_data())
    client = Stub(ok({"available": True}), ok({**PERSONAL, "title": title}))
    assert "Meeting booked" in await client.agent().execute(second)
    assert client.calls[-1].arguments["title"] == title


@pytest.mark.parametrize(
    "message", ["Book a meeting tomorrow at 3:30", "Book a meeting at 3:30 tomorrow"]
)
async def test_one_digit_clock_preserves_minutes_after_clarification(message):
    first = turn(message)
    client = Stub()
    assert await client.agent().execute(first) == QUESTIONS["clock_period"]
    assert not client.calls
    saved = ConversationState.model_validate(first.state).as_data()
    followup = turn("PM", saved)
    client = Stub(ok({"available": False}))
    await client.agent().execute(followup)
    assert [a.name for a in client.calls] == ["check_availability"]
    assert client.calls[0].arguments["start_at"] == "2030-05-07T15:30:00+05:30"


@pytest.mark.parametrize("clock, hour", [("03:30", "03"), ("15:30", "15")])
async def test_two_digit_hour_retains_explicit_24_hour_clock(clock, hour):
    client = Stub(ok({"available": False}))
    await client.agent().execute(turn(f"Book a meeting tomorrow at {clock}"))
    assert client.calls[0].arguments["start_at"] == f"2030-05-07T{hour}:30:00+05:30"
