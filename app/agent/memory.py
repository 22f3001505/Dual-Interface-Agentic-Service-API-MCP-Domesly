"""Durable actor-scoped turns. Never wait on an LLM or MCP while holding a DB connection."""

import os
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID, uuid4, uuid5

from sqlalchemy import (
    Column,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    MetaData,
    String,
    Table,
    Text,
    Uuid,
    delete,
    func,
    insert,
    select,
    update,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.ext.asyncio import AsyncConnection

from app.db import transaction

memory_schema = MetaData()
instant = DateTime(timezone=True)
conversations = Table(
    "conversations",
    memory_schema,
    Column("id", Uuid, primary_key=True),
    Column("actor_id", Uuid, nullable=False),
    Column("timezone", String(64), nullable=False),
    Column("state", JSONB, nullable=False),
    Column("expires_at", instant, nullable=False, index=True),
    Column("lease_until", instant),
    Column("active_turn", Uuid),
)
turns = Table(
    "turns",
    memory_schema,
    Column("id", Uuid, primary_key=True),
    Column(
        "conversation_id", Uuid, ForeignKey("conversations.id", ondelete="CASCADE"), nullable=False
    ),
    Column("request_id", Uuid, nullable=False),
    Column("correlation_id", Uuid, nullable=False),
    Column("message", Text, nullable=False),
    Column("reply", Text),
    Column("created_at", instant, nullable=False, server_default=func.clock_timestamp()),
    Column("status", String(16), nullable=False),
    Index("turns_by_conversation", "conversation_id", "created_at"),
)
tool_runs = Table(
    "tool_runs",
    memory_schema,
    Column("turn_id", Uuid, ForeignKey("turns.id", ondelete="CASCADE"), primary_key=True),
    Column("step", Integer, primary_key=True),
    Column("event", JSONB, nullable=False),
    Column("created_at", instant, nullable=False, server_default=func.clock_timestamp()),
)

TTL = timedelta(days=max(1, min(365, int(os.getenv("CONVERSATION_TTL_DAYS", "30")))))
CONTEXT = max(2, min(40, int(os.getenv("CONTEXT_MESSAGES", "20"))))
Data = dict[str, Any]


class ConversationError(Exception):
    def __init__(self, code: str):
        self.code = code


async def create(actor: UUID, timezone: str) -> Data:
    record = dict(
        id=uuid4(), actor_id=actor, timezone=timezone, expires_at=datetime.now(UTC) + TTL, state={}
    )
    async with transaction("agent", actor) as conn:
        expired = (
            select(conversations.c.id).where(conversations.c.expires_at <= func.now()).limit(100)
        )
        await conn.execute(delete(conversations).where(conversations.c.id.in_(expired)))
        await conn.execute(insert(conversations).values(**record))
    return record


async def _load(conn: AsyncConnection, actor: UUID, cid: UUID, *, lock: bool = False) -> Data:
    c = conversations.c
    stmt = select(conversations).where(c.id == cid, c.actor_id == actor, c.expires_at > func.now())
    if lock:
        stmt = stmt.with_for_update()
    row = (await conn.execute(stmt)).mappings().first()
    if not row:
        raise ConversationError("not_found")
    return dict(row)


async def _messages(conn: AsyncConnection, cid: UUID, limit: int, offset: int = 0) -> list[Data]:
    t = turns.c
    rows = (
        (
            await conn.execute(
                select(t.id, t.message, t.reply, t.created_at, t.status)
                .where(t.conversation_id == cid)
                .order_by(t.created_at.desc())
                .limit(limit)
                .offset(offset)
            )
        )
        .mappings()
        .all()
    )
    messages = []
    for row in reversed(rows):
        for role, content in (("user", row.message), ("assistant", row.reply)):
            if content:
                messages.append(
                    dict(
                        turn_id=row.id,
                        role=role,
                        content=content,
                        created_at=row.created_at,
                        status=row.status,
                    )
                )
    return messages


async def inspect(actor: UUID, cid: UUID, limit: int, offset: int, *, runs: bool) -> list[Data]:
    async with transaction("agent", actor) as conn:
        await _load(conn, actor, cid)
        if not runs:
            return await _messages(conn, cid, limit, offset)
        t, r = turns.c, tool_runs.c
        rows = (
            (
                await conn.execute(
                    select(
                        t.request_id,
                        t.correlation_id,
                        t.conversation_id,
                        r.turn_id,
                        r.step,
                        r.created_at,
                        r.event,
                    )
                    .join_from(turns, tool_runs)
                    .where(t.conversation_id == cid)
                    .order_by(t.created_at.desc(), r.step.desc())
                    .limit(limit)
                    .offset(offset)
                )
            )
            .mappings()
            .all()
        )
        return [dict(row, actor_id=actor) for row in reversed(rows)]


@dataclass
class Lease:
    id: UUID
    conversation_id: UUID
    timezone: str
    state: Data
    history: list[dict[str, str]]
    actor: UUID
    step: int = 0

    async def record(self, event: Data) -> None:
        self.step += 1
        async with transaction("agent", self.actor) as conn:
            await conn.execute(
                insert(tool_runs).values(turn_id=self.id, step=self.step, event=event)
            )

    async def finish(self, reply: str, state: Data, status: str = "completed") -> Data:
        c = conversations.c
        async with transaction("agent", self.actor) as conn:
            owned = await conn.scalar(
                update(conversations)
                .where(c.id == self.conversation_id, c.active_turn == self.id)
                .values(
                    state=state,
                    lease_until=None,
                    active_turn=None,
                    expires_at=datetime.now(UTC) + TTL,
                )
                .returning(c.id)
            )
            if not owned:
                raise ConversationError("lease_lost")
            await conn.execute(
                update(turns).where(turns.c.id == self.id).values(reply=reply, status=status)
            )
        return dict(turn_id=self.id, reply=reply, status=status)


def unknown_reply(turn_id: UUID) -> str:
    return f"Turn interrupted. Check operation {uuid5(turn_id, 'mutation')} before retrying any change."


async def reserve(
    actor: UUID, cid: UUID, key: UUID, message: str, request_id: UUID, correlation_id: UUID
) -> Lease | Data:
    tid = uuid5(cid, str(key))
    async with transaction("agent", actor) as conn:
        row = await _load(conn, actor, cid, lock=True)
        now = datetime.now(UTC)
        t, c = turns.c, conversations.c
        if row["active_turn"] and row["lease_until"] <= now:
            # Crash recovery never replays a possible side effect on speculation.
            prior = row["active_turn"]
            await conn.execute(
                update(turns)
                .where(t.id == prior)
                .values(status="unknown", reply=unknown_reply(prior))
            )
            row["state"] = {}
            await conn.execute(
                update(conversations)
                .where(c.id == cid)
                .values(active_turn=None, lease_until=None, state=row["state"])
            )
            row["active_turn"] = None
        existing = (await conn.execute(select(turns).where(t.id == tid))).mappings().first()
        if existing:
            if existing.message != message:
                raise ConversationError("idempotency_conflict")
            if existing.reply:
                return dict(turn_id=tid, reply=existing.reply, status=existing.status)
        if row["active_turn"]:
            raise ConversationError("busy")
        messages = await _messages(conn, cid, CONTEXT // 2)
        history = [
            dict(role=m["role"], content=m["content"])
            for m in messages
            if m["status"] == "completed"
        ]
        await conn.execute(
            insert(turns).values(
                id=tid,
                conversation_id=cid,
                message=message,
                request_id=request_id,
                correlation_id=correlation_id,
                status="running",
            )
        )
        await conn.execute(
            update(conversations)
            .where(c.id == cid)
            .values(active_turn=tid, lease_until=now + timedelta(seconds=90), expires_at=now + TTL)
        )
        return Lease(tid, cid, row["timezone"], row["state"], history, actor)
