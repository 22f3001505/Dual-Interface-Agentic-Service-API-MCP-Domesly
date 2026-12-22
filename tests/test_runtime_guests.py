"""Directory matches, guest corrections and preserving every requested participant."""

from uuid import uuid4

import pytest
from runtime_support import (
    ACTOR,
    BOOK,
    CATALOG,
    MEETING,
    RAHUL,
    REFERENCE,
    ZONE,
    Script,
    Stub,
    ok,
    turn,
)

from app.agent.prompts import _functions, _messages
from app.agent.replies import ERRORS
from app.agent.turn import QUESTIONS, Action


async def test_ambiguous_name_stops_before_change():
    client = Stub(ok({"users": [RAHUL, {**RAHUL, "id": str(uuid4())}]}))
    assert await client.agent().execute(turn("Add Rahul.", REFERENCE)) == QUESTIONS["member"]
    assert len(client.calls) == 1


@pytest.mark.parametrize(
    "prompt",
    [
        "Book a meeting titled Budget with Rah on 2039-06-11 at 10 AM.",
        "Remove Rah.",
        "Add Rah.",
        "Make Rah optional.",
    ],
)
async def test_partial_directory_match_never_changes_a_meeting(prompt):
    client = Stub(ok({"users": [RAHUL]}))
    request = turn(prompt, REFERENCE)
    assert await client.agent().execute(request) == QUESTIONS["member"]
    assert client.calls == [Action("find_users", {"query": "rah"})]
    assert "pending_action" not in request.state


async def test_live_planner_cannot_complete_a_partial_name_or_use_an_unverified_roster_id():
    args = {"appointment_id": MEETING["id"], "user_id": RAHUL["id"]}
    for lookups in [[], [Action("find_users", {"query": "Rahul"})]]:
        client = Stub(ok({"users": [RAHUL]}))
        request = turn("Remove Rah.", REFERENCE)
        planner = Script(*lookups, Action("remove_meeting_member", args))
        assert await client.agent(planner).execute(request) == QUESTIONS["member"]
        assert "pending_action" not in request.state and client.calls == lookups


@pytest.mark.parametrize("names", [["Rahul", "RAHUL"], ["Rah"], ["Priya"], [], ["Rahul"]])
async def test_name_based_booking_requires_a_complete_exact_directory_match(names):
    args = {k: MEETING[k] for k in ("start_at", "end_at", "timezone", "title")}
    request = turn("Book a meeting with Rahul tomorrow at 10 AM")
    planner = Script(Action("book_appointment", {**args, "guest_names": names}))
    client = Stub(ok({"users": [RAHUL]}), ok({"available": True}))
    reply = await client.agent(planner).execute(request)
    if names == ["Rahul"]:
        assert "with Rahul" in reply
        assert request.state["pending_action"]["arguments"]["member_ids"] == [RAHUL["id"]]
        assert [a.name for a in client.calls] == ["find_users", "check_availability"]
    else:
        assert reply == QUESTIONS["member"]
        assert "pending_action" not in request.state
        assert all(a.name == "find_users" for a in client.calls)


@pytest.mark.parametrize(
    "fields",
    [
        {"guest_names": "Rahul"},
        {"guest_names": [""]},
        {"guest_names": [1]},
        {"guest_names": ["Rahul"] * 5},
        {"guest_names": [], "member_ids": [RAHUL["id"]]},
        {"guest_names": [], "operation_id": str(uuid4())},
    ],
)
async def test_reject_invalid_guest_plans_before_directory_io(fields):
    planner = Script(Action("book_appointment", fields))
    client = Stub()
    assert await client.agent(planner).execute(turn(BOOK)) == ERRORS["invalid"]
    assert not client.calls


async def test_planner_clarifying_a_named_guest_gets_one_directory_lookup():
    request = turn('Arrange a call called "Budget" with Rahul. Start at 2030-05-07T10:00:00+05:30.')
    ask = Action("clarify", {"topic": "member"})
    client = Stub(ok({"users": [RAHUL]}))
    planner = Script(ask, ask)
    assert await client.agent(planner).execute(request) == QUESTIONS["member"]
    assert client.calls == [Action("find_users", {"query": "Rahul"})]
    assert planner.choose.await_count == 2
    assert "pending_action" not in request.state


@pytest.mark.parametrize(
    "message",
    [
        'Call it "Plan with Rahul".',
        "Arrange a call with Bob.",
        "Arrange a call with Rah.",
        "Arrange a call with Rahul Singh.",
        "Arrange a call with Rahul. Invite Priya.",
    ],
)
async def test_clarification_never_guesses_a_guest_to_look_up(message):
    request = turn(message)
    client = Stub()
    planner = Script(Action("clarify", {"topic": "member"}))
    assert await client.agent(planner).execute(request) == QUESTIONS["member"]
    assert not client.calls


async def test_name_correction_preserves_a_single_guest_draft():
    client = Stub(ok({"users": [RAHUL]}), ok({"users": [RAHUL]}), ok({"available": False}))
    first = turn("Book a meeting with Rahu tomorrow at ten AM")
    assert await client.agent().execute(first) == QUESTIONS["member"]
    second = turn("Rahul", first.state)
    assert "unavailable for you and Rahul" in await client.agent().execute(second)
    assert client.calls[-1].arguments["start_at"] == MEETING["start_at"]
    assert second.state == {}


@pytest.mark.parametrize("names", ["Rahul and Bob", "Bob, Rahul"])
async def test_correcting_a_single_unknown_guest_preserves_the_other_guest(names):
    priya = {"id": str(uuid4()), "name": "Priya", "timezone": ZONE}
    known = ok({"users": [RAHUL]})
    replacement = ok({"users": [priya]})
    lookups = [known, replacement] if names.startswith("Rahul") else [replacement, known]
    before = [known] if names.startswith("Rahul") else []
    client = Stub(*before, ok({"users": []}), *lookups, ok({"available": False}))
    first = turn(f"Book a meeting with {names} tomorrow at 10 AM for 45 minutes.")
    assert await client.agent().execute(first) == QUESTIONS["member"]
    corrected = turn("Priya", first.state)
    reply = await client.agent().execute(corrected)
    assert "unavailable" in reply and "Rahul" in reply and "Priya" in reply
    check = client.calls[-1]
    assert check.name == "check_availability"
    assert set(check.arguments["member_ids"]) == {RAHUL["id"], priya["id"]}
    assert check.arguments["end_at"] == "2030-05-07T10:45:00+05:30"


@pytest.mark.parametrize("names,reply", [("Bob and Max", "Priya"), ("Rahul and Max", "Rahul")])
async def test_unclear_correction_never_drops_a_participant(names, reply):
    client = Stub()
    state = {
        "booking_draft": f"Book a meeting with {names} tomorrow at 10 AM",
        "clarification": "member",
    }
    assert await client.agent().execute(turn(reply, state)) == QUESTIONS["intent"]
    assert not client.calls


async def test_no_directory_match_cannot_turn_into_live_solo_booking():
    window = {k: MEETING[k] for k in ("start_at", "end_at", "timezone", "title")}
    planner = Script(Action("find_users", {"query": "Nobody"}), Action("book_appointment", window))
    client = Stub(ok({"users": []}))
    request = turn("Book with Nobody.")
    assert await client.agent(planner).execute(request) == QUESTIONS["member"]
    assert "pending_action" not in request.state and len(client.calls) == 1


async def test_mixed_missing_and_resolved_guest_cannot_become_a_smaller_booking():
    window = {key: MEETING[key] for key in ("start_at", "end_at", "timezone", "title")}
    client = Stub(ok({"users": [RAHUL]}), ok({"users": []}))
    planner = Script(
        Action("find_users", {"query": "Rahul"}),
        Action("find_users", {"query": "Max"}),
        Action("book_appointment", {**window, "member_ids": [RAHUL["id"]]}),
    )
    request = turn("Book a meeting with Rahul and Max tomorrow at 10 AM")
    assert await client.agent(planner).execute(request) == QUESTIONS["member"]
    assert "pending_action" not in request.state and len(client.calls) == 2


@pytest.mark.parametrize(
    "clause,complete",
    [
        ("with Rahul and Bob next Friday at 10 AM if available", False),
        ("with Rahul and Bob tomorrow at 10 AM if available", False),
        ("with Rahul next Friday at 10 AM", True),
        ("with Rahul tomorrow at 10 AM if available", True),
    ],
)
async def test_live_planner_must_resolve_the_full_invitation_even_with_conditions(clause, complete):
    args = {k: MEETING[k] for k in ("start_at", "end_at", "timezone", "title")}
    if "next Friday" in clause:
        args["start_at"] = "2030-05-10T10:00:00+05:30"
        args["end_at"] = "2030-05-10T10:30:00+05:30"
    request = turn(f"Please book a meeting {clause}.")
    planner = Script(Action("book_appointment", {**args, "guest_names": ["Rahul"]}))
    client = Stub(ok({"users": [RAHUL]}), ok({"available": True}))
    reply = await client.agent(planner).execute(request)
    if complete:
        assert "with Rahul" in reply
        assert request.state["pending_action"]["arguments"]["member_ids"] == [RAHUL["id"]]
    else:
        assert reply == QUESTIONS["member"]
        assert "pending_action" not in request.state
        assert [call.name for call in client.calls] == ["find_users"]


@pytest.mark.parametrize("outcome", ["corrected", "missing", "other_tool"])
async def test_live_guest_cannot_disappear_between_availability_and_preview(outcome):
    window = {k: MEETING[k] for k in ("start_at", "end_at", "timezone")}
    guests = [RAHUL["id"]]
    available = Action("check_availability", {**window, "member_ids": guests})
    incomplete = Action("book_appointment", {**window, "title": "Meeting"})
    correction = {
        "corrected": Action("book_appointment", {**incomplete.arguments, "member_ids": guests}),
        "missing": incomplete,
        "other_tool": Action("answer"),
    }[outcome]
    planner = Script(Action("find_users", {"query": "Rahul"}), available, incomplete, correction)
    client = Stub(ok({"users": [RAHUL]}), ok({"available": True}))
    request = turn("Book a meeting with Rahul tomorrow at 10 AM")
    reply = await client.agent(planner).execute(request)
    assert planner.choose.await_count == 4 and len(client.calls) == 2
    assert RAHUL["id"] in _messages(request)[0]["content"]
    assert sum(e["status"] == "retry" for e in client.events) == 1
    if outcome == "corrected":
        assert "Rahul" in reply and "yes or no" in reply
        assert request.state["pending_action"]["arguments"]["member_ids"] == guests
    else:
        assert reply == QUESTIONS["member"] and "pending_action" not in request.state
    for f in _functions(CATALOG):
        if f["function"]["name"] in {"book_appointment", "check_availability"}:
            assert "guest_names" in f["function"]["parameters"]["required"]
            assert "member_ids" not in CATALOG[f["function"]["name"]].inputSchema["required"]


async def test_live_both_of_us_keeps_the_guest_and_normalizes_the_implicit_organizer():
    window = {k: MEETING[k] for k in ("start_at", "end_at", "timezone")}
    people = [str(ACTOR), RAHUL["id"]]
    planner = Script(
        Action("find_users", {"query": "Rahul"}),
        Action("check_availability", {**window, "member_ids": people}),
        Action("book_appointment", {**window, "member_ids": people, "title": "Meeting"}),
    )
    client = Stub(ok({"users": [RAHUL]}), ok({"available": True}))
    request = turn("Book with Rahul. Make sure both of us are free.")
    assert "with Rahul" in await client.agent(planner).execute(request)
    assert client.calls[-1].arguments["member_ids"] == [RAHUL["id"]]
    assert request.state["pending_action"]["arguments"]["member_ids"] == [RAHUL["id"]]
    assert people == [str(ACTOR), RAHUL["id"]]
    for item in _functions(CATALOG, (RAHUL["id"],)):
        function = item["function"]
        if function["name"] in {"check_availability", "book_appointment"}:
            field = function["parameters"]["properties"]["member_ids"]
            assert field["items"]["enum"] == [RAHUL["id"]]
