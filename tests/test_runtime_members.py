"""Roster reads and confirmed changes to meeting membership."""

from datetime import timedelta
from uuid import uuid4

import pytest
from runtime_support import MEETING, PERSONAL, RAHUL, REFERENCE, Script, Stub, error, ok, turn

from app.agent.replies import ERRORS
from app.agent.state import ConversationState
from app.agent.turn import QUESTIONS, Action


async def test_verified_roster_ends_planning_before_a_name_search_can_replace_it():
    provider = Script(
        Action("list_meeting_members", {"appointment_id": MEETING["id"]}),
        Action("find_users", {"query": "Rahul"}),
        Action("answer"),
    )
    client = Stub(ok({"members": MEETING["members"]}))
    request = turn("Who is attending that meeting?", REFERENCE)
    reply = await client.agent(provider).execute(request)
    assert "Alice (organizer)" in reply and "Rahul (required)" in reply
    assert provider.choose.await_count == 1 and len(client.calls) == 1
    assert request.state == REFERENCE


@pytest.mark.parametrize(
    "mistake",
    [
        Action("clarify", {"topic": "member"}),
        Action("find_users", {"query": "Rahul"}),
        Action("cancel_appointment", {"appointment_id": MEETING["id"]}),
    ],
)
async def test_explicit_roster_request_cannot_turn_into_a_name_search_or_edit(mistake):
    planner = Script(mistake)
    client = Stub(ok({"members": MEETING["members"]}))
    request = turn("Who is attending that meeting?", REFERENCE)
    result = await client.agent(planner).execute(request)
    assert "Alice (organizer)" in result and "Rahul (required)" in result
    assert client.calls == [Action("list_meeting_members", {"appointment_id": MEETING["id"]})]
    assert request.state == REFERENCE


async def test_full_meeting_response_also_answers_roster_without_more_inference():
    ref = {"appointment_id": MEETING["id"]}
    planner = Script(Action("get_appointment", ref))
    client = Stub(ok(MEETING))
    reply = await client.agent(planner).execute(turn("Who is attending?", REFERENCE))
    assert reply == "Attending: Alice (organizer), Rahul (required)."
    assert planner.choose.await_count == 1 and client.calls == [Action("get_appointment", ref)]


@pytest.mark.parametrize(
    "message, tool",
    [
        ("Add Rahul.", "add_meeting_member"),
        ("Make Rahul optional.", "update_meeting_member"),
        ("Remove Rahul.", "remove_meeting_member"),
    ],
)
async def test_member_commands_resolve_verified_id(message, tool):
    client = Stub(ok({"users": [RAHUL]}), ok(MEETING), error("conflict"))
    assert await client.agent().execute(turn(message, REFERENCE)) == ERRORS["conflict"]
    assert client.calls[-1].name == tool
    assert client.calls[-1].arguments["user_id"] == RAHUL["id"]


@pytest.mark.parametrize(
    "operation,role,phrase",
    [
        ("add_meeting_member", "required", "Add Rahul as required"),
        ("update_meeting_member", "optional", "Update Rahul as optional"),
        ("remove_meeting_member", None, "Remove Rahul"),
    ],
)
async def test_live_membership_previews_bind_target_guest_role_and_version(operation, role, phrase):
    original = PERSONAL if operation == "add_meeting_member" else MEETING
    arguments = {"appointment_id": MEETING["id"], "user_id": RAHUL["id"]}
    if role:
        arguments["role"] = role
    planner = Script(Action("find_users", {"query": "Rahul"}), Action(operation, arguments))
    client = Stub(ok({"users": [RAHUL]}), ok(original))
    request = turn("Change Rahul's attendance", REFERENCE)
    proposal = await client.agent(planner).execute(request)
    assert phrase in proposal and MEETING["id"] in proposal
    pending = request.state["pending_action"]
    assert pending["name"] == operation
    assert pending["arguments"] == {**arguments, "expected_version": MEETING["version"]}
    assert len(client.calls) == 2


@pytest.mark.parametrize("message", ["Add Rahul.", "Remove Rahul.", "Make Rahul required."])
async def test_planner_cannot_reverse_an_explicit_membership_request(message):
    wrong = Action(
        "update_meeting_member",
        {"user_id": RAHUL["id"], "role": "optional", "appointment_id": MEETING["id"]},
    )
    client = Stub(ok({"users": [RAHUL]}))
    request = turn(message, REFERENCE)
    assert (
        await client.agent(Script(Action("find_users", {"query": "Rahul"}), wrong)).execute(request)
        == QUESTIONS["intent"]
    )
    assert "pending_action" not in request.state and len(client.calls) == 1


@pytest.mark.parametrize(
    "message,preview",
    [
        ("Add", "Add Rahul as required"),
        ("Invite", "Add Rahul as required"),
        ("Remove", "Remove Rahul"),
        ("Make Rah optional.", "Update Rahul as optional"),
    ],
)
async def test_one_word_guest_correction_requires_preview(message, preview):

    matching = ok({"users": [RAHUL]})
    client = Stub(*([matching] if "Rah" in message else []), matching, ok(MEETING))
    first = turn(message, REFERENCE)
    assert await client.agent().execute(first) == QUESTIONS["member"]
    saved = ConversationState.model_validate(first.state).as_data()
    follow = turn("Rahul.", saved)
    reply = await client.agent().execute(follow)
    assert reply.startswith(preview) and MEETING["id"] in reply
    assert "member_draft" not in follow.state
    assert follow.state["pending_action"]["arguments"]["expected_version"] == MEETING["version"]
    assert all(call.name in {"find_users", "get_appointment"} for call in client.calls)


@pytest.mark.parametrize("scenario", ["expired", "changed", "unrelated"])
async def test_guest_followup_cannot_edit_another_meeting(scenario):
    client = Stub()
    first = turn("Remove", REFERENCE)
    assert await client.agent().execute(first) == QUESTIONS["member"]
    follow = turn("Rahul" if scenario != "unrelated" else "Never mind.", first.state)
    if scenario == "expired":
        follow.now += timedelta(minutes=6)
    if scenario == "changed":
        follow.state["last_appointment_id"] = str(uuid4())
    await client.agent().execute(follow)
    assert "member_draft" not in follow.state
    assert not client.calls and "pending_action" not in follow.state
