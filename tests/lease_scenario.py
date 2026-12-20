"""Run in the disposable agent container to retain the original worker instance."""

import asyncio
import sys
from datetime import timedelta
from uuid import UUID, uuid4, uuid5

from sqlalchemy import func, update

from app import db
from app.agent import memory
from app.agent.providers import Action
from app.identity import USERS


async def exercise(cid):
    actor = USERS["Sam"]
    key = uuid4()
    args = (actor, cid, key, "hello", uuid4(), uuid4())
    old = await memory.reserve(*args)
    assert not old.write_possible
    target = str(uuid4())
    await old.stage(
        Action(
            "cancel_appointment",
            {
                "appointment_id": target,
                "expected_version": 1,
                "operation_id": str(uuid5(old.id, "mutation")),
            },
        )
    )
    assert old.write_possible
    async with db.transaction("agent", actor) as conn:
        await conn.execute(
            update(memory.conversations)
            .where(memory.conversations.c.id == cid)
            .values(lease_until=func.now() - timedelta(seconds=1))
        )
    recovered = await memory.reserve(*args)
    assert recovered.change.arguments["appointment_id"] == target
    for task in (old.record({"status": "late"}), old.finish("late", {}, duration_ms=1)):
        try:
            await task
        except memory.ConversationError as exc:
            assert exc.code == "lease_lost"
        else:
            raise AssertionError("Stale worker retained write access")
    await recovered.lease.finish("unknown", {}, "unknown", duration_ms=1, recovered=True)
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
