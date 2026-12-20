"""Run in the disposable agent container to retain the original worker instance."""

import asyncio
import sys
from datetime import timedelta
from uuid import UUID, uuid4, uuid5

from sqlalchemy import func, select, update

from app import db
from app.agent import memory
from app.agent.providers import Action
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
    await wait_past(old.deadline)
    try:
        await old.renew()
    except memory.ConversationError as exc:
        assert exc.code == "lease_lost"
    else:
        raise AssertionError("Expired worker was able to renew")

    recovered = await memory.reserve(*args)
    assert recovered.change.arguments["appointment_id"] == target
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
