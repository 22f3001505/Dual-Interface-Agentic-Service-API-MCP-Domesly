"""Cancellation targets, authorization, confirmation and version conflicts."""

import json
from datetime import timedelta
from uuid import uuid4

import pytest
from runtime_support import MEETING, REFERENCE, Script, Stub, error, ok, turn

from app.agent.replies import ERRORS
from app.agent.state import ConversationState
from app.agent.turn import QUESTIONS, Action


@pytest.mark.parametrize("pending", [True, False])
@pytest.mark.parametrize(
    "message", ["Don’t cancel it", "Please do not cancel it.", "No, don't cancel", "Never move it"]
)
async def test_negative_instructions_expire_proposals_without_asking_a_model(message, pending):
    planner = Script(Action("cancel_appointment", {"appointment_id": MEETING["id"]}))
    client = Stub()
    request = turn(message, REFERENCE)
    if pending:
        request.state["pending_action"] = {
            "name": "cancel_appointment",
            "arguments": {"appointment_id": MEETING["id"]},
            "expires": request.now.timestamp() + 300,
        }
    reply = await client.agent(planner).execute(request)
    assert "won't" in reply if pending else reply == QUESTIONS["intent"]
    assert "pending_action" not in request.state
    assert "no active confirmation" in await client.agent(planner).execute(
        turn("Yes", request.state)
    )
    planner.choose.assert_not_awaited()
    client.discover.assert_not_awaited()
    client.call.assert_not_awaited()


async def test_explicit_cancel_without_prior_focus_only_allows_the_given_target():
    client = Stub(ok(MEETING))
    prompt = turn(f"Cancel meeting {MEETING['id']}")
    assert "Cancel" in await client.agent().execute(prompt)
    assert prompt.state["pending_action"]["arguments"]["appointment_id"] == MEETING["id"]
    assert [a.name for a in client.calls] == ["get_appointment"]
    for action in (
        Action("reschedule_appointment", {}),
        Action("cancel_appointment", {"appointment_id": str(uuid4())}),
    ):
        client = Stub()
        prompt = turn(f"Cancel {MEETING['id']}", REFERENCE)
        reply = await client.agent(Script(action)).execute(prompt)
        assert reply in (QUESTIONS["intent"], QUESTIONS["appointment"])
        assert not client.calls and "pending_action" not in prompt.state


async def test_cancel_cannot_become_a_reschedule():
    client = Stub()
    request = turn("Cancel that meeting.", REFERENCE)
    planner = Script(Action("reschedule_appointment", {}))
    assert await client.agent(planner).execute(request) == QUESTIONS["intent"]
    assert not client.calls and "pending_action" not in request.state


@pytest.mark.parametrize("decline", [True, False], ids=["decline", "supersede"])
@pytest.mark.parametrize("legacy", [False, True], ids=["current", "legacy"])
async def test_explicit_cancel_replaces_focus_and_next_move_requires_review(decline, legacy):
    other = {**MEETING, "id": str(uuid4())}
    refreshed = {**other, "version": other["version"] + 1}
    client = Stub(ok(MEETING), ok(other), ok(refreshed))
    first = turn(f"Show {MEETING['id']}")
    assert MEETING["id"] in await client.agent().execute(first)
    cancel = turn(f"Cancel {other['id']}", ConversationState.model_validate(first.state).as_data())
    assert other["id"] in await client.agent().execute(cancel)
    cancel.state["pending_action"]["proposal_id"] = str(uuid4())
    if legacy:
        # Older conversations retained the previously selected meeting alongside the preview.
        cancel.state.update(REFERENCE)
    else:
        assert cancel.state["last_appointment_id"] == other["id"]
        assert "last_appointment_version" not in cancel.state
    saved = ConversationState.model_validate(cancel.state).as_data()
    if decline:
        stop = turn("No", saved)
        await client.agent().execute(stop)
        assert "pending_action" not in stop.state
        saved = ConversationState.model_validate(stop.state).as_data()

    move = turn("Move it to 11 AM", saved)
    reply = await client.agent().execute(move)
    assert other["id"] in reply and "Reply yes or no" in reply
    proposal = move.state["pending_action"]
    assert proposal["name"] == "reschedule_appointment"
    assert proposal["arguments"]["appointment_id"] == other["id"]
    assert proposal["arguments"]["expected_version"] == refreshed["version"]
    assert client.calls == [
        Action("get_appointment", {"appointment_id": meeting["id"]})
        for meeting in (MEETING, other, refreshed)
    ]


async def test_only_owner_can_propose_a_change():
    client = Stub(ok(MEETING))
    request = turn("Cancel that meeting.", REFERENCE)
    request.actor_id = uuid4()
    assert await client.agent().execute(request) == ERRORS["forbidden"]
    assert "pending_action" not in request.state


async def test_cancellation_binding_and_optimistic_version():
    client = Stub(ok(MEETING), error("version_conflict"))
    first = turn("Cancel it.", REFERENCE)
    assert "yes or no" in await client.agent().execute(first)
    assert [c.name for c in client.calls] == ["get_appointment"]
    followup = turn("Yes, cancel it.", first.state)
    assert await client.agent().execute(followup) == ERRORS["version_conflict"]
    assert client.calls[-1].arguments["expected_version"] == MEETING["version"]
    assert client.calls[-1].arguments["appointment_id"] == MEETING["id"]
    assert "pending_action" not in followup.state
    assert "secret" not in json.dumps(client.events)


@pytest.mark.parametrize(
    "reply", ["Yes.", "Yes?", "No.", "Decline.", "Yes, and add Bob.", "Who is attending?"]
)
async def test_confirmation_expires_or_is_cleared(reply):
    client = Stub(ok(MEETING), ok({"members": MEETING["members"]}))
    first = turn("Cancel it.", REFERENCE)
    await client.agent().execute(first)
    followup = turn(reply, first.state)
    if reply == "Yes.":
        followup.now += timedelta(minutes=6)
    response = await client.agent().execute(followup)
    if reply == "Decline.":
        assert "won't make that change" in response
    assert "pending_action" not in followup.state
    assert all(c.name != "cancel_appointment" for c in client.calls)
