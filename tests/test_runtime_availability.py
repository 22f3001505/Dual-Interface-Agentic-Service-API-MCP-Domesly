"""Availability checks must honor the requested time and guests without booking."""

import pytest
from runtime_support import MEETING, RAHUL, REFERENCE, ZONE, Script, Stub, ok, turn

from app.agent.turn import QUESTIONS, Action


@pytest.mark.parametrize(
    "prompt",
    [
        "Is Rahul free tomorrow at 10 AM?",
        "Check if Rahul and I can meet tomorrow at 10 AM.",
        "Would Rahul and I be free tomorrow at 10 AM?",
        "Could Rahul and I meet tomorrow at 10 AM?",
    ],
)
async def test_group_availability_overrides_solo_check_and_wrong_time(prompt):
    wrong = dict(
        start_at="2030-05-08T13:00:00Z",
        end_at="2030-05-08T13:30:00Z",
        timezone="UTC",
        member_ids=[],
    )
    client = Stub(ok({"users": [RAHUL]}), ok({"available": False}))
    planner = Script(
        Action("find_users", {"query": "Rahul"}),
        Action("check_availability", wrong),
        Action("answer"),
    )
    reply = await client.agent(planner).execute(turn(prompt))
    assert "unavailable for you and Rahul" in reply and "2030-05-07 10:00 AM" in reply
    assert client.calls[-1].arguments["member_ids"] == [RAHUL["id"]]
    assert client.calls[-1].arguments["timezone"] == ZONE


@pytest.mark.parametrize("lookup", [True, False])
async def test_broad_availability_cannot_publish_a_solo_result_as_a_group(lookup):
    window = {k: MEETING[k] for k in ("start_at", "end_at", "timezone")}
    steps = [Action("find_users", {"query": "Rahul"})] if lookup else []
    client = Stub(ok({"users": [RAHUL]}), ok({"available": True}))
    planner = Script(*steps, Action("check_availability", window), Action("answer"))
    reply = await client.agent(planner).execute(turn("Could Rahul join me at that time?"))
    assert reply == QUESTIONS["member"]


@pytest.mark.parametrize(
    "message",
    [
        "Are Rahul and Bob available next Friday at 10 AM?",
        "Check if Bob is available next Tuesday at 10 AM.",
        "When would Bob be available next Tuesday?",
        "Could Bob and I meet next Tuesday at 10 AM?",
        "Could I meet with Bob next Tuesday at 10 AM?",
    ],
)
async def test_unknown_subject_cannot_be_dropped_from_a_broad_availability_check(message):
    window = {k: MEETING[k] for k in ("start_at", "end_at", "timezone")}
    lookups = []
    results = []
    if "Rahul" in message:
        lookups.append(Action("find_users", {"query": "Rahul"}))
        results.append(ok({"users": [RAHUL]}))
        window["member_ids"] = [RAHUL["id"]]
    client = Stub(*results, ok({"available": True}))
    planner = Script(*lookups, Action("check_availability", window), Action("answer"))
    assert await client.agent(planner).execute(turn(message)) == QUESTIONS["member"]
    assert client.calls == lookups


async def test_availability_date_followup_keeps_guests_and_duration():
    client = Stub(ok({"users": [RAHUL]}), ok({"available": True}))
    first = turn("Is Rahul free at 3 PM for one hour?")
    assert await client.agent().execute(first) == QUESTIONS["date_time"]
    second = turn("Tomorrow.", first.state)
    reply = await client.agent().execute(second)
    assert "03:00 PM–04:00 PM" in reply and "available for you and Rahul" in reply
    assert second.state == {}
    assert [a.name for a in client.calls] == ["find_users", "check_availability"]


async def test_clock_first_availability_keeps_duration_and_guest():
    client = Stub(ok({"users": [RAHUL]}), ok({"available": True}))
    prompt = turn("Is Rahul free at 10 AM tomorrow for 45 minutes?")
    reply = await client.agent().execute(prompt)
    assert "available for you and Rahul" in reply
    assert client.calls[-1].arguments["end_at"] == "2030-05-07T10:45:00+05:30"


@pytest.mark.parametrize(
    "message,available,expect_preview",
    [
        ("Book a meeting with Rahul tomorrow at 10 AM", True, True),
        ("Book a meeting with Rahul tomorrow at 10 AM", False, False),
        ("Is Rahul available tomorrow at 10 AM?", True, False),
        ("Could you check in with Rahul about tomorrow?", True, False),
    ],
)
async def test_model_stops_after_availability_without_issuing_a_write(
    message, available, expect_preview
):
    window = {key: MEETING[key] for key in ("start_at", "end_at", "timezone")}
    planner = Script(
        Action("find_users", {"query": "Rahul"}),
        Action("check_availability", {**window, "member_ids": [RAHUL["id"]]}),
        Action("answer"),
    )
    request = turn(message)
    client = Stub(ok({"users": [RAHUL]}), ok({"available": available}))
    reply = await client.agent(planner).execute(request)
    assert ("yes or no" in reply) == expect_preview
    assert ("pending_action" in request.state) == expect_preview
    assert [c.name for c in client.calls] == ["find_users", "check_availability"]


@pytest.mark.parametrize(
    "message",
    [
        "Am I free at 10 AM tomorrow?",
        "When would Rahul be available next Tuesday?",
        "Do I have any free time tomorrow at 10 AM?",
        "Could we meet tomorrow at 10 AM?",
        "Could Rahul and I meet next Friday at 10 AM?",
        "Check availability from 10 until noon.",
    ],
)
async def test_plain_availability_never_offers_a_booking_even_with_an_unparsed_date(message):
    client = Stub()
    args = {k: MEETING[k] for k in ("start_at", "end_at", "timezone", "title")}
    planner = Script(Action("book_appointment", args))
    request = turn(message, REFERENCE)
    reply = await client.agent(planner).execute(request)
    assert "yes or no" not in reply and "pending_action" not in request.state
    assert not client.calls
    assert set(planner.choose.await_args.args[1]) == {"check_availability", "find_users"}
