import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4, uuid5

import pytest

from app.agent import main, memory, runtime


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
    result = main.respond(request, lease.conversation_id, main.Prompt(message="Yes"), uuid4())
    if isinstance(error, asyncio.CancelledError):
        with pytest.raises(asyncio.CancelledError):
            await result
    else:
        assert (await result)["status"] == "unknown"
    reply, state, status = finish.await_args.args
    assert str(uuid5(lease.id, "mutation")) in reply
    assert status == "unknown" and state == {}
    assert record.await_args.args[0]["status"] == "unknown"
    assert "never logged" not in str(record.await_args)
