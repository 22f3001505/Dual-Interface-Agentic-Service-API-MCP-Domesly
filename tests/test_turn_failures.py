import asyncio
from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4, uuid5

import pytest

from app.agent import main, memory, runtime
from app.web import EmptyQuery


@pytest.mark.parametrize(
    "error", [runtime.UnknownOutcome(), TimeoutError(), asyncio.CancelledError()]
)
async def test_unverified_turn_cannot_preserve_pending_change(monkeypatch, error):
    lease = memory.Lease(
        uuid4(),
        uuid4(),
        "UTC",
        {"pending_action": {"name": "cancel_appointment"}, "last_appointment_id": str(uuid4())},
        [],
        uuid4(),
        datetime.now(UTC),
        write_possible=True,
    )
    record = AsyncMock()
    finish = AsyncMock(return_value={"status": "unknown"})
    monkeypatch.setattr(lease, "record", record)
    monkeypatch.setattr(lease, "finish", finish)
    monkeypatch.setattr(memory, "reserve", AsyncMock(return_value=lease))
    monkeypatch.setattr(runtime, "run", AsyncMock(side_effect=error))
    request = SimpleNamespace(
        state=SimpleNamespace(
            actor_id=uuid4(), request_id=uuid4(), correlation_id=uuid4(), token="never logged"
        )
    )
    result = main.respond(
        request, lease.conversation_id, main.Prompt(message="Yes"), uuid4(), EmptyQuery()
    )
    if isinstance(error, asyncio.CancelledError):
        with pytest.raises(asyncio.CancelledError):
            await result
    else:
        assert (await result)["status"] == "unknown"
    reply, state, status = finish.await_args.args
    assert str(uuid5(lease.id, "mutation")) in reply
    assert status == "unknown" and state == {}
    record.assert_not_awaited()
    assert finish.await_args.kwargs["error"] == type(error).__name__
    assert "never logged" not in str(finish.await_args)


@pytest.mark.parametrize("error", [TimeoutError(), asyncio.CancelledError()])
async def test_interruption_before_a_write_never_invents_a_pending_operation(monkeypatch, error):
    lease = memory.Lease(uuid4(), uuid4(), "UTC", {}, [], uuid4(), datetime.now(UTC))
    finish = AsyncMock(return_value={"status": "completed"})
    monkeypatch.setattr(lease, "finish", finish)
    monkeypatch.setattr(memory, "reserve", AsyncMock(return_value=lease))
    monkeypatch.setattr(runtime, "run", AsyncMock(side_effect=error))
    request = SimpleNamespace(
        state=SimpleNamespace(
            actor_id=lease.actor, request_id=uuid4(), correlation_id=uuid4(), token="test"
        )
    )
    result = main.respond(
        request, lease.conversation_id, main.Prompt(message="Book a meeting"), uuid4(), EmptyQuery()
    )
    if isinstance(error, asyncio.CancelledError):
        with pytest.raises(asyncio.CancelledError):
            await result
        assert finish.await_args.kwargs["error"] == "CancelledError"
    else:
        assert (await result)["status"] == "completed"
        assert finish.await_args.kwargs["error"] == "planning_timeout"
    reply, state = finish.await_args.args
    assert "before any change" in reply
    assert str(uuid5(lease.id, "mutation")) not in reply
    assert not state


@pytest.mark.parametrize("failure", ["missing", "unavailable", "different_change"])
async def test_abandoned_checkpoint_never_resends_a_mutation(monkeypatch, failure):
    from app.agent import recovery
    from app.agent.client import ToolUnavailable
    from app.agent.state import Change

    lease = memory.Lease(uuid4(), uuid4(), "UTC", {}, [], uuid4(), datetime.now(UTC))
    finish = AsyncMock()
    monkeypatch.setattr(lease, "finish", finish)
    change = Change(
        name="cancel_appointment", arguments={"appointment_id": str(uuid4()), "expected_version": 2}
    )
    tools = AsyncMock()
    tools.__aenter__.return_value = tools
    monkeypatch.setattr(recovery, "RemoteTools", lambda *_: tools)
    if failure == "different_change":
        monkeypatch.setattr(recovery, "verified", lambda *_: {"tool": "book_appointment"})
    else:
        tools.call.side_effect = (
            ToolUnavailable() if failure == "unavailable" else runtime.Rejected("not_found")
        )
    await recovery.reconcile(memory.Recovery(lease, change), "secret", uuid4())
    tools.call.assert_awaited_once()
    assert tools.call.await_args.args[0].name == "get_operation_status"
    assert finish.await_args.args[1:] == ({}, "unknown")
    assert finish.await_args.kwargs["recovered"] is True
    assert "secret" not in str(finish.await_args)


def test_invalid_or_conflicting_saved_state_fails_closed():
    from pydantic import ValidationError

    from app.agent.state import Change, ConversationState

    for name, args in [
        ("find_users", {"query": "Rahul"}),
        ("cancel_appointment", {"appointment_id": str(uuid4())}),
        ("book_appointment", {"operation_id": str(uuid4())}),
    ]:
        with pytest.raises(ValidationError):
            Change(name=name, arguments=args)
    with pytest.raises(ValidationError):
        ConversationState(booking_draft="Book", availability_draft="Check")
