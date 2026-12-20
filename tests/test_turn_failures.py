import asyncio
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4, uuid5

import pytest

from app.agent import main, memory, runtime
from app.web import EmptyQuery


async def test_renewal_does_not_publish_deadline_until_commit(monkeypatch):
    lease = memory.Lease(uuid4(), uuid4(), "UTC", {}, [], uuid4(), datetime.now(UTC))
    initial = lease.deadline
    now = initial - timedelta(seconds=1)
    monkeypatch.setattr(lease, "_lock", AsyncMock(return_value=now))
    rollback = True

    @asynccontextmanager
    async def tx(role, actor):
        assert role == "agent" and actor == lease.actor
        yield AsyncMock()
        assert lease.deadline == initial
        if rollback:
            raise OSError("commit failed")

    monkeypatch.setattr(memory, "transaction", tx)
    with pytest.raises(OSError):
        await lease.renew()
    assert lease.deadline == initial
    rollback = False
    await lease.renew()
    assert lease.deadline == now + memory.LEASE


async def test_heartbeat_retries_then_stops_on_loss_of_ownership(monkeypatch, caplog):
    lease = memory.Lease(uuid4(), uuid4(), "UTC", {}, [], uuid4(), datetime.now(UTC))
    renew = AsyncMock(side_effect=[TimeoutError("private"), memory.ConversationError("lease_lost")])
    monkeypatch.setattr(lease, "renew", renew)
    monkeypatch.setattr(memory, "RENEW_INTERVAL", 0.01)
    async with asyncio.timeout(1):
        await lease._heartbeat(asyncio.Event(), asyncio.get_running_loop().time() + 1)
    assert renew.await_count == 2
    assert "Turn renewal deferred" in caplog.text and "private" not in caplog.text


async def test_heartbeat_joins_pending_renewal_before_turn_closes(monkeypatch):
    lease = memory.Lease(uuid4(), uuid4(), "UTC", {}, [], uuid4(), datetime.now(UTC))
    entered, release, committed = asyncio.Event(), asyncio.Event(), asyncio.Event()

    async def renew():
        entered.set()
        await release.wait()
        committed.set()

    monkeypatch.setattr(lease, "renew", renew)
    monkeypatch.setattr(memory, "RENEW_INTERVAL", 0.01)
    async with asyncio.timeout(1):
        async with lease.keep_alive(1):
            await entered.wait()
            asyncio.get_running_loop().call_soon(release.set)
        assert committed.is_set()


async def test_execution_deadline_also_bounds_renewal_if_transport_swallows_cancel(monkeypatch):
    lease = memory.Lease(uuid4(), uuid4(), "UTC", {}, [], uuid4(), datetime.now(UTC))
    renew = AsyncMock()
    monkeypatch.setattr(lease, "renew", renew)
    monkeypatch.setattr(memory, "RENEW_INTERVAL", 0.01)
    async with lease.keep_alive(0.005):
        with pytest.raises(asyncio.CancelledError):
            await asyncio.sleep(0.2)
        await asyncio.sleep(0.025)
    renew.assert_not_awaited()


async def test_stale_turn_skips_finalization(monkeypatch):
    lease = memory.Lease(uuid4(), uuid4(), "UTC", {}, [], uuid4(), datetime.now(UTC))
    finish = AsyncMock()
    monkeypatch.setattr(lease, "finish", finish)
    monkeypatch.setattr(memory, "reserve", AsyncMock(return_value=lease))
    monkeypatch.setattr(
        runtime, "run", AsyncMock(side_effect=memory.ConversationError("lease_lost"))
    )
    request = SimpleNamespace(
        state=SimpleNamespace(
            actor_id=lease.actor, request_id=uuid4(), correlation_id=uuid4(), token="test"
        )
    )
    with pytest.raises(memory.ConversationError) as exc:
        await main.respond(
            request, lease.conversation_id, main.Prompt(message="Hello"), uuid4(), EmptyQuery()
        )
    assert exc.value.code == "lease_lost"
    finish.assert_not_awaited()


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


@pytest.mark.parametrize("failure", ["missing", "unavailable", "different_change", "expired"])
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
    elif failure == "expired":
        tools.call.return_value = {
            "ok": False,
            "data": {},
            "error": {"code": "operation_expired", "message": "untrusted details"},
        }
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
    if failure == "expired":
        reply = finish.await_args.args[0]
        assert "expired" in reply and "Check your calendar" in reply
        assert "untrusted details" not in reply and "Check operation" not in reply
        assert finish.await_args.kwargs["error"] == "operation_expired"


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


@pytest.mark.parametrize("checkpoint", [{}, {"name": "broken"}, None])
async def test_invalid_receipt_never_proves_no_write(checkpoint):
    row = {
        "actor_id": uuid4(),
        "id": uuid4(),
        "timezone": "UTC",
        "active_turn": uuid4(),
        "in_flight": checkpoint,
        "verified_result": {"operation_id": str(uuid4())},
    }
    conn = AsyncMock()
    conn.scalar.return_value = 1
    recovery = await memory._recovery(conn, row, datetime.now(UTC))
    assert recovery.lease.write_possible
    assert recovery.change is None
    assert recovery.local_reply() is None
