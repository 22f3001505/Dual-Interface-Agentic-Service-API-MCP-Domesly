"""Run in the disposable agent container to retain the original worker instance."""

import asyncio
import sys
from datetime import timedelta
from uuid import UUID, uuid4, uuid5

from sqlalchemy import func, select, update

from app import db
from app.agent import memory
from app.agent.turn import Action
from app.identity import USERS


async def exercise(cid):
    actor = USERS["Sam"]
    key = uuid4()
    args = (actor, cid, key, "hello", uuid4(), uuid4())
    # Keep real clock, SQL and actor fencing. Shorten both timers solely in
    # this disposable subprocess so the test exercises a full expiry cycle.
    assert memory.LEASE == timedelta(seconds=15) and memory.RENEW_INTERVAL == 5
    memory.LEASE = timedelta(seconds=3)
    memory.RENEW_INTERVAL = 0.5

    async def wait_past(deadline):
        async with db.transaction("agent", actor) as conn:
            now = await conn.scalar(select(func.clock_timestamp()))
        await asyncio.sleep(max(0, (deadline - now).total_seconds()) + 0.1)

    old = await memory.reserve(*args)
    assert not old.write_possible
    initial = old.deadline
    async with old.keep_alive(60):
        await wait_past(initial)
        assert old.deadline > initial
        try:
            await memory.reserve(*args)
        except memory.ConversationError as exc:
            assert exc.code == "busy"
        else:
            raise AssertionError("Healthy worker lost its turn during model inference")
        await asyncio.gather(old.renew(), old.record({"status": "selected"}))

    target = str(uuid4())
    action = Action(
        "cancel_appointment",
        {
            "appointment_id": target,
            "expected_version": 1,
            "operation_id": str(uuid5(old.id, "mutation")),
        },
    )
    await old.stage(action)
    assert old.write_possible
    async with db.transaction("agent", actor) as conn:
        await conn.execute(
            update(memory.conversations)
            .where(memory.conversations.c.id == cid)
            .values(verified_result={"operation_id": str(uuid4()), "tool": action.name})
        )
    await wait_past(old.deadline)
    # Discard an unrelated receipt once, leaving the original pending intent
    # available for an authenticated lookup without blocking later batches.
    await memory.sweep_abandoned()
    try:
        await old.renew()
    except memory.ConversationError as exc:
        assert exc.code == "lease_lost"
    else:
        raise AssertionError("Expired worker was able to renew")

    recovered = await memory.reserve(*args)
    assert recovered.change.arguments["appointment_id"] == target
    assert recovered.receipt is None and recovered.local_reply() is None
    assert recovered.lease.step == 1
    for task in (
        old.renew(),
        old.record({"status": "late"}),
        old.stage(action),
        old.finish("late", {}, duration_ms=1),
    ):
        try:
            await task
        except memory.ConversationError as exc:
            assert exc.code == "lease_lost"
        else:
            raise AssertionError("Stale worker retained write access")
    result = await recovered.lease.finish("unknown", {}, "unknown", duration_ms=1, recovered=True)
    assert await memory.reserve(*args) == result

    # MCP cleanup times out after the receipt committed but before record()
    # returned to the worker. The terminal step must follow the durable step.
    cleanup_args = (actor, cid, uuid4(), "Confirm cancellation", uuid4(), uuid4())
    cleanup = await memory.reserve(*cleanup_args)
    op = str(uuid5(cleanup.id, "mutation"))
    await cleanup.stage(Action(action.name, {**action.arguments, "operation_id": op}))
    snapshot = {
        "id": target,
        "title": "Private receipt",
        "timezone": "UTC",
        "start_at": "2390-03-01T10:00:00Z",
        "end_at": "2390-03-01T11:00:00Z",
        "status": "cancelled",
        "version": 2,
        "organizer_id": str(actor),
        "members": [{"id": str(actor), "name": "Sam", "role": "organizer"}],
    }
    await cleanup.record(
        {"tool": action.name, "status": "committed", "arguments": {"operation_id": op}}, snapshot
    )
    cleanup.step = 0
    reply = await cleanup.finish(
        memory.unknown_reply(cleanup.id), {}, "unknown", duration_ms=60000, error="TimeoutError"
    )
    assert reply["status"] == "completed" and target in reply["reply"]
    assert await memory.reserve(*cleanup_args) == reply
    events = await memory.inspect(actor, cid, 10, 0, runs=True)
    steps = [row["event"] for row in events if row["turn_id"] == cleanup.id]
    assert [event["status"] for event in steps] == ["committed", "completed"]
    assert steps[-1]["recovered"] and steps[-1]["error"] == "TimeoutError"
    assert "Private receipt" not in str(steps)

    # Losing the acknowledgement of an earlier planning step must also
    # preserve step order and the specific pre-write failure.
    stalled_args = (actor, cid, uuid4(), "Look up a meeting", uuid4(), uuid4())
    stalled = await memory.reserve(*stalled_args)
    await stalled.record({"status": "selected"})
    stalled.step = 0
    saved = await stalled.interrupted_before_write(error="planning_timeout", duration_ms=60000)
    assert saved["status"] == "completed" and "before any change" in saved["reply"]
    assert await memory.reserve(*stalled_args) == saved
    events = await memory.inspect(actor, cid, 10, 0, runs=True)
    steps = [row["event"] for row in events if row["turn_id"] == stalled.id]
    assert [event["status"] for event in steps] == ["selected", "completed"]
    assert steps[-1]["error"] == "planning_timeout"

    # Simulate a preview planned 45s earlier. A replay keeps the saved expiry.
    preview_args = (actor, cid, uuid4(), "Cancel it", uuid4(), uuid4())
    preview = await memory.reserve(*preview_args)
    async with db.transaction("agent", actor) as conn:
        before = await conn.scalar(select(func.clock_timestamp()))
    proposal = {
        "name": "cancel_appointment",
        "arguments": {"appointment_id": target, "expected_version": 1},
        "expires": before.timestamp() + 255,
    }
    reply = await preview.finish("Confirm?", {"pending_action": proposal}, duration_ms=45000)

    async def expiry():
        async with db.transaction("agent", actor) as conn:
            state = await conn.scalar(
                select(memory.conversations.c.state).where(memory.conversations.c.id == cid)
            )
            return state["pending_action"]["expires"]

    deadline = await expiry()
    assert deadline >= before.timestamp() + 300
    assert await memory.reserve(*preview_args) == reply
    assert await expiry() == deadline

    # A worker that disappeared during planning cannot submit a late change.
    planning_args = (actor, cid, uuid4(), "Plan a meeting", uuid4(), uuid4())
    planning = await memory.reserve(*planning_args)
    async with db.transaction("agent", actor) as conn:
        await conn.execute(
            update(memory.conversations)
            .where(memory.conversations.c.id == cid)
            .values(lease_until=func.now() - timedelta(seconds=1))
        )
    await asyncio.gather(memory.sweep_abandoned(), memory.sweep_abandoned())
    messages = await memory.inspect(actor, cid, 1, 0, runs=False)
    assert len(messages) == 2 and messages[-1]["status"] == "completed"
    assert "before any change" in messages[-1]["content"]
    events = await memory.inspect(actor, cid, 10, 0, runs=True)
    recovered = [row["event"] for row in events if row["turn_id"] == planning.id]
    assert len(recovered) == 1 and recovered[0]["recovered"]
    assert "operation_id" not in recovered[0]
    try:
        await planning.finish("late", {}, duration_ms=1)
    except memory.ConversationError as exc:
        assert exc.code == "lease_lost"
    else:
        raise AssertionError("Swept turn could be overwritten")
    assert (await memory.reserve(*planning_args))["reply"] == messages[-1]["content"]
    async with db.transaction("agent", actor) as conn:
        await conn.execute(
            update(memory.conversations)
            .where(memory.conversations.c.id == cid)
            .values(expires_at=func.now() - timedelta(seconds=1))
        )
    await memory.sweep_expired()
    await db.dispose()


if __name__ == "__main__":
    asyncio.run(exercise(UUID(sys.argv[1])))
