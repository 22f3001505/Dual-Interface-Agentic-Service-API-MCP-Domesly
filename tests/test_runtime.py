"""Tool discovery, execution limits, retries and write reconciliation."""

import asyncio
import json
from uuid import uuid5

import httpx
import pytest
from runtime_support import (
    BOOK,
    MEETING,
    PERSONAL,
    RAHUL,
    REFERENCE,
    Script,
    Stub,
    error,
    ok,
    turn,
)

from app.agent import runtime
from app.agent.client import ToolUnavailable
from app.agent.replies import ERRORS
from app.agent.runtime import MAX_STEPS
from app.agent.turn import QUESTIONS, Action


async def test_discovery_and_clarification_to_booking():
    client = Stub(ok({"users": [RAHUL]}), ok({"available": True}), ok(MEETING))
    first = turn("Book a meeting with Rahul.")
    assert await client.agent().execute(first) == QUESTIONS["date_time"]
    second = turn("Tomorrow at 10 AM.", first.state)
    second.history = [{"role": "user", "content": first.message}]
    reply = await client.agent().execute(second)
    assert "booked" in reply and "Rahul" in reply and "10:00 AM" in reply
    assert second.state == REFERENCE
    assert [c.name for c in client.calls] == [
        "find_users",
        "check_availability",
        "book_appointment",
    ]
    assert client.calls[2].arguments["member_ids"] == [RAHUL["id"]]
    assert client.calls[2].arguments["operation_id"] == str(uuid5(second.turn_id, "mutation"))
    assert client.events[-1]["status"] == "committed"
    assert "rahul" not in json.dumps(client.events).lower()


async def test_step_limit():
    request = turn("loop")
    client = Stub(*[ok({"users": []})] * MAX_STEPS)
    planner = Script(*[Action("find_users", {"query": "x"})] * MAX_STEPS)
    assert await client.agent(planner).execute(request) == ERRORS["limit"]
    assert len(client.calls) == MAX_STEPS


async def test_bounded_read_retry():
    client = Stub(ToolUnavailable(), ok({"available": False}))
    assert "unavailable" in await client.agent().execute(turn(BOOK))
    assert client.calls[0] == client.calls[1]
    assert any(e["status"] == "retry" for e in client.events)


async def test_external_cancellation_propagates():
    client = Stub(asyncio.CancelledError())
    with pytest.raises(asyncio.CancelledError):
        await client.agent().execute(turn(BOOK))
    assert len(client.calls) == 1


async def test_tool_timeout_is_bounded(monkeypatch):
    async def stalled(action):
        await asyncio.sleep(10)

    monkeypatch.setattr(runtime, "TOOL_TIMEOUT", 0.01)
    client = Stub()
    client.call.side_effect = stalled
    assert await client.agent().execute(turn(BOOK)) == ERRORS["unavailable"]
    assert len(client.calls) == 2


async def test_stalled_provider_attempts_are_bounded_before_tool_execution(monkeypatch):
    async def stalled(*_args):
        await asyncio.sleep(10)

    monkeypatch.setattr(runtime, "MODEL_TIMEOUT", 0.01)
    planner = Script()
    planner.choose.side_effect = stalled
    client = Stub()
    assert await client.agent(planner).execute(turn(BOOK)) == ERRORS["provider"]
    assert planner.choose.await_count == 2
    assert sum(e["status"] == "retry" for e in client.events) == 1
    client.call.assert_not_awaited()


async def test_provider_failures_are_bounded_and_sanitized():
    provider = Script(httpx.ConnectError("secret"), httpx.ConnectError("secret"))
    client = Stub()
    assert await client.agent(provider).execute(turn("test")) == ERRORS["provider"]
    assert provider.choose.await_count == 2
    assert not client.calls and "secret" not in json.dumps(client.events)


async def test_timeout_reconciles_without_replaying_write():
    client = Stub(
        ok({"available": True}),
        TimeoutError(),
        ok({"tool": "book_appointment", "status": "committed", "result": PERSONAL}),
    )
    request = turn(BOOK)
    assert "booked" in await client.agent().execute(request)
    assert request.state == REFERENCE
    assert [a.name for a in client.calls] == [
        "check_availability",
        "book_appointment",
        "get_operation_status",
    ]
    assert client.calls[1].arguments["operation_id"] == client.calls[2].arguments["operation_id"]


@pytest.mark.parametrize(
    "bad",
    [
        ToolUnavailable(),
        ok({}),
        ok({**MEETING, "status": "cancelled"}),
        error("unavailable"),
        ok({**PERSONAL, "start_at": "2030-05-06T13:00:00+05:30"}),
        ok(MEETING),
    ],
)
async def test_unknown_outcomes_never_claim_success(bad):
    client = Stub(ok({"available": True}), bad, error("not_found"))
    request = turn(BOOK)
    with pytest.raises(runtime.UnknownOutcome) as exc:
        await client.agent().execute(request)
    assert client.calls[1].arguments["operation_id"] in str(exc.value)
    assert not request.state


async def test_lost_cancellation_cannot_be_reconciled_with_old_status():
    client = Stub(ok(MEETING), ok(MEETING), error("not_found"))
    request = turn("Cancel it.", REFERENCE)
    await client.agent().execute(request)
    with pytest.raises(runtime.UnknownOutcome):
        await client.agent().execute(turn("yes", request.state))


async def test_rejects_member_change_with_unverified_role():
    client = Stub(
        ok({"users": [RAHUL]}), ok(MEETING), ok({**MEETING, "version": 5}), error("not_found")
    )
    with pytest.raises(runtime.UnknownOutcome):
        await client.agent().execute(turn("Make Rahul optional.", REFERENCE))


async def test_unverified_booking_role_is_never_reported_as_success():
    guest = {**MEETING["members"][1], "role": "optional"}
    snapshot = {**MEETING, "members": [MEETING["members"][0], guest]}
    client = Stub(ok({"users": [RAHUL]}), ok({"available": True}), ok(snapshot), error("not_found"))
    with pytest.raises(runtime.UnknownOutcome):
        await client.agent().execute(turn("Book a meeting with Rahul tomorrow at 10 AM"))
