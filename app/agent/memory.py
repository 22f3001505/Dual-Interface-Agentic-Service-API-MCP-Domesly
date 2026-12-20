"""Durable actor-scoped turns. Never wait on an LLM or MCP while holding a DB connection."""

import asyncio
import logging
import os
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any, Literal
from uuid import UUID, uuid4, uuid5

from pydantic import ValidationError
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
    or_,
    select,
    update,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncConnection

from app.agent.client import ToolUnavailable
from app.agent.contracts import verified
from app.agent.replies import render
from app.agent.state import Change, ConversationState
from app.agent.turn import Action, is_approval, is_decline
from app.db import transaction
from app.identity import USERS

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
    Column("in_flight", JSONB(none_as_null=True)),
    Column("verified_result", JSONB(none_as_null=True)),
)
Index(
    "active_leases_by_actor",
    conversations.c.actor_id,
    conversations.c.lease_until,
    postgresql_where=conversations.c.active_turn.is_not(None),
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
    Column("proposal_id", Uuid),
    Column("reply_to_proposal", Uuid),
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
LEASE = timedelta(seconds=15)
RENEW_INTERVAL = LEASE.total_seconds() / 3
RECOVERY_BATCH = 8
Data = dict[str, Any]


class ConversationError(Exception):
    def __init__(self, code: str):
        self.code = code


async def _purge(conn: AsyncConnection) -> None:
    c = conversations.c
    expired = (
        select(c.id)
        .where(c.expires_at <= func.now())
        .order_by(c.expires_at)
        .limit(100)
        .with_for_update(skip_locked=True)
    )
    await conn.execute(delete(conversations).where(c.id.in_(expired)))


async def sweep_expired() -> None:
    """Purge idle accounts too, respecting RLS and skipping rows in use."""
    for actor in USERS.values():
        try:
            async with transaction("agent", actor) as conn:
                await _purge(conn)
        except (SQLAlchemyError, OSError) as exc:
            logging.getLogger(__name__).warning(
                "Conversation purge deferred (%s)", type(exc).__name__
            )


async def maintain_memory() -> None:
    loop = asyncio.get_running_loop()
    next_purge = loop.time()
    while True:
        await sweep_abandoned()
        if loop.time() >= next_purge:
            await sweep_expired()
            next_purge = loop.time() + 3600
        await asyncio.sleep(RENEW_INTERVAL)


async def create(actor: UUID, timezone: str) -> Data:
    record = dict(
        id=uuid4(), actor_id=actor, timezone=timezone, expires_at=datetime.now(UTC) + TTL, state={}
    )
    async with transaction("agent", actor) as conn:
        await _purge(conn)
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
                select(t.id, t.message, t.reply, t.created_at, t.status, t.proposal_id)
                .where(t.conversation_id == cid)
                .order_by(t.created_at.desc(), t.id.desc())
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
                        proposal_id=row.proposal_id if role == "assistant" else None,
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
                    .order_by(t.created_at.desc(), t.id.desc(), r.step.desc())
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
    deadline: datetime
    step: int = 0
    write_possible: bool = False
    _gate: asyncio.Lock = field(default_factory=asyncio.Lock, init=False, repr=False, compare=False)

    async def _lock(self, conn: AsyncConnection) -> datetime:
        # An expired worker must never append steps after recovery or override
        # a reply. Recovery keeps the same turn ID but has a different deadline.
        c = conversations.c
        owner = (
            select(c.id)
            .where(
                c.id == self.conversation_id,
                c.active_turn == self.id,
                c.lease_until == self.deadline,
            )
            .with_for_update()
            .subquery()
        )
        # Read the database clock after obtaining the row lock. A worker can
        # expire while queued behind a competing transaction.
        locked_at = await conn.scalar(select(func.clock_timestamp()).select_from(owner))
        if not isinstance(locked_at, datetime) or locked_at >= self.deadline:
            raise ConversationError("lease_lost")
        return locked_at

    async def renew(self) -> None:
        # Serialize with record, stage and finish until the new fencing value
        # is committed and published to this worker.
        async with self._gate:
            async with transaction("agent", self.actor) as conn:
                deadline = await self._lock(conn) + LEASE
                await conn.execute(
                    update(conversations)
                    .where(conversations.c.id == self.conversation_id)
                    .values(lease_until=deadline)
                )
            self.deadline = deadline

    async def _heartbeat(self, stopped: asyncio.Event, until: float) -> None:
        while not stopped.is_set():
            try:
                async with asyncio.timeout(RENEW_INTERVAL):
                    await stopped.wait()
                return
            except TimeoutError:
                pass
            # A transport that swallows cancellation cannot hold the turn forever.
            if asyncio.get_running_loop().time() >= until:
                return
            try:
                async with asyncio.timeout_at(min(until, asyncio.get_running_loop().time() + 3)):
                    await self.renew()
            except ConversationError:
                # Ownership was lost. Every checkpoint still verifies the fence.
                return
            except (SQLAlchemyError, OSError) as exc:
                logging.getLogger(__name__).warning(
                    "Turn renewal deferred (%s)", type(exc).__name__
                )

    @asynccontextmanager
    async def keep_alive(self, seconds: float) -> AsyncIterator[None]:
        """Give execution and its heartbeat a common monotonic deadline."""
        until = asyncio.get_running_loop().time() + seconds
        stopped = asyncio.Event()
        task = asyncio.create_task(self._heartbeat(stopped, until))
        try:
            async with asyncio.timeout_at(until):
                yield
        finally:
            stopped.set()
            await task

    async def stage(self, action: Action) -> None:
        """Persist exact private intent before the MCP write leaves the process."""
        args = dict(action.arguments)
        if args.pop("operation_id") != str(uuid5(self.id, "mutation")):
            raise ValueError("Unexpected operation key")
        change = Change(name=action.name, arguments=args)
        async with self._gate, transaction("agent", self.actor) as conn:
            await self._lock(conn)
            await conn.execute(
                update(conversations)
                .where(conversations.c.id == self.conversation_id)
                .values(in_flight=change.model_dump(mode="json"))
            )
        # The runtime cannot send a mutation until this checkpoint returns.
        self.write_possible = True

    async def _append(self, conn: AsyncConnection, event: Data) -> None:
        await conn.execute(
            insert(tool_runs).values(turn_id=self.id, step=self.step + 1, event=event)
        )

    async def record(self, event: Data, snapshot: Data | None = None) -> None:
        async with self._gate, transaction("agent", self.actor) as conn:
            await self._lock(conn)
            if snapshot is not None:
                # The private receipt and the redacted commit event must survive together.
                key = event["arguments"]["operation_id"]
                if event["status"] != "committed" or key != str(uuid5(self.id, "mutation")):
                    raise ValueError("Unexpected operation receipt")
                receipt = dict(operation_id=key, tool=event["tool"], result=snapshot)
                await conn.execute(
                    update(conversations)
                    .where(conversations.c.id == self.conversation_id)
                    .values(verified_result=receipt)
                )
            await self._append(conn, event)
        self.step += 1

    async def interrupted_before_write(
        self, *, error: str, duration_ms: int, recovered: bool = False
    ) -> Data:
        return await self.finish(
            _interruption_reply(error),
            {},
            error=error,
            duration_ms=duration_ms,
            recovered=recovered,
        )

    async def finish(
        self,
        reply: str,
        state: Data,
        status: Literal["completed", "unknown"] = "completed",
        *,
        duration_ms: int,
        error: str | None = None,
        recovered: bool = False,
    ) -> Data:
        async with self._gate, transaction("agent", self.actor) as conn:
            locked_at = await self._lock(conn)
            if not recovered and (error is not None or status == "unknown"):
                # A timeout can interrupt MCP cleanup or the return from a
                # successful database commit. Check durable evidence under
                # the fence before discarding it or choosing the final step.
                row = await conn.execute(
                    select(conversations).where(conversations.c.id == self.conversation_id)
                )
                recovery = await _recovery(conn, dict(row.mappings().one()), self.deadline)
                self.step = recovery.lease.step
                if recovery.lease.write_possible and (result := recovery.local_reply()):
                    reply, state = result
                    status = "completed"
                    recovered = True
            return await self._finish_locked(
                conn,
                locked_at,
                reply,
                state,
                status,
                duration_ms=duration_ms,
                error=error,
                recovered=recovered,
            )

    async def _finish_locked(
        self,
        conn: AsyncConnection,
        locked_at: datetime,
        reply: str,
        state: Data,
        status: Literal["completed", "unknown"] = "completed",
        *,
        duration_ms: int,
        error: str | None = None,
        recovered: bool = False,
    ) -> Data:
        proposal_id = None
        if pending := state.get("pending_action"):
            proposal_id = uuid4()
            state = {**state, "pending_action": {**pending, "proposal_id": proposal_id}}
        saved = ConversationState.model_validate(state)
        summary = (
            "Reply persisted" if status == "completed" else "Turn interrupted. Check operation."
        )
        if recovered and not self.write_possible:
            summary = "Recovered interrupted turn before any change was submitted"
        elif recovered and status == "completed":
            summary = "Recovered verified operation and saved reply"
        elif recovered and error == "operation_expired":
            summary = "The saved operation result expired before verification"
        terminal: Data = dict(
            tool="agent",
            status=status,
            summary=summary,
            duration_ms=duration_ms,
        )
        if error:
            terminal["error"] = error
        if recovered:
            terminal["recovered"] = True
            if self.write_possible:
                terminal["operation_id"] = str(uuid5(self.id, "mutation"))

        # Start a new preview's five minutes when saving the reply. Time
        # spent waiting for a model must not consume the approval window.
        if saved.pending_action:
            saved.pending_action.expires = locked_at.timestamp() + 300
        changed = await conn.scalar(
            update(turns)
            .where(
                turns.c.id == self.id,
                turns.c.conversation_id == self.conversation_id,
                turns.c.status == "running",
            )
            .values(reply=reply, status=status, proposal_id=proposal_id)
            .returning(turns.c.id)
        )
        if not changed:
            raise ConversationError("lease_lost")
        await self._append(conn, terminal)
        await conn.execute(
            update(conversations)
            .where(conversations.c.id == self.conversation_id)
            .values(
                state=saved.as_data(),
                in_flight=None,
                verified_result=None,
                lease_until=None,
                active_turn=None,
                expires_at=locked_at + TTL,
            )
        )
        return dict(turn_id=self.id, reply=reply, status=status, proposal_id=proposal_id)


@dataclass(frozen=True)
class Recovery:
    lease: Lease
    change: Change | None
    receipt: Data | None = None

    def local_reply(self) -> tuple[str, Data] | None:
        """Use only evidence the previous worker durably saved for this turn."""
        if self.change is None:
            if not self.lease.write_possible:
                return _interruption_reply("LeaseExpired"), {}
            return None
        receipt = self.receipt
        key = str(uuid5(self.lease.id, "mutation"))
        if (
            not isinstance(receipt, dict)
            or receipt.get("operation_id") != key
            or receipt.get("tool") != self.change.name
        ):
            return None
        action = Action(self.change.name, {**self.change.arguments, "operation_id": key})
        try:
            data = verified(action, {"ok": True, "data": receipt.get("result")}, self.lease.actor)
        except ToolUnavailable:
            # Wait for the next authenticated MCP lookup.
            return None
        return render(action, data), {
            "last_appointment_id": data["id"],
            "last_appointment_version": data["version"],
        }


def _interruption_reply(error: str) -> str:
    reason = "timed out" if error == "planning_timeout" else "was interrupted"
    return f"The request {reason} before any change was submitted. Please try again."


def unknown_reply(turn_id: UUID) -> str:
    return f"Turn interrupted. Check operation {uuid5(turn_id, 'mutation')} before retrying any change."


async def _recovery(conn: AsyncConnection, row: Data, deadline: datetime) -> Recovery:
    prior = row["active_turn"]
    step = await conn.scalar(select(func.max(tool_runs.c.step)).where(tool_runs.c.turn_id == prior))
    # Only a fenced, explicitly empty checkpoint proves no write could have left.
    # NULL on a running legacy turn lacks that guarantee.
    checkpoint = row["in_flight"]
    lease = Lease(
        prior,
        row["id"],
        row["timezone"],
        {},
        [],
        row["actor_id"],
        deadline,
        step or 0,
        write_possible=checkpoint != {} or row["verified_result"] is not None,
    )
    try:
        change = Change.model_validate(checkpoint) if checkpoint else None
    except ValidationError:
        # A damaged checkpoint cannot authorize a lookup or prove non-execution.
        logging.getLogger(__name__).warning("Invalid recovery checkpoint")
        change = None
    return Recovery(lease, change, row["verified_result"])


async def sweep_abandoned() -> None:
    """Close expired turns locally under the row lock. Never impersonate an actor at MCP."""
    c = conversations.c
    for actor in USERS.values():
        stmt = (
            select(conversations, func.now().label("db_now"))
            .where(
                c.actor_id == actor,
                c.active_turn.is_not(None),
                c.lease_until <= func.now(),
                c.expires_at > func.now(),
                or_(c.in_flight == {}, c.verified_result.is_not(None)),
            )
            .order_by(c.lease_until)
            .limit(RECOVERY_BATCH)
            .with_for_update(skip_locked=True)
        )
        try:
            async with transaction("agent", actor) as conn:
                for row in (await conn.execute(stmt)).mappings():
                    try:
                        recovery = await _recovery(conn, dict(row), row.lease_until)
                        if result := recovery.local_reply():
                            await recovery.lease._finish_locked(
                                conn,
                                row.db_now,
                                *result,
                                duration_ms=0,
                                error=None if recovery.lease.write_possible else "LeaseExpired",
                                recovered=True,
                            )
                        else:
                            # A receipt that failed verification will never
                            # improve on retry. Leave the staged intent for
                            # authenticated reconciliation and free a batch slot.
                            await conn.execute(
                                update(conversations)
                                .where(c.id == row.id)
                                .values(
                                    verified_result=None,
                                    in_flight=row.in_flight if recovery.change else None,
                                )
                            )
                            logging.getLogger(__name__).warning("Unverifiable receipt deferred")
                    except (ValidationError, ConversationError) as exc:
                        logging.getLogger(__name__).warning(
                            "Invalid abandoned turn (%s)", type(exc).__name__
                        )
        except (SQLAlchemyError, OSError) as exc:
            logging.getLogger(__name__).warning("Turn recovery deferred (%s)", type(exc).__name__)


async def reserve(
    actor: UUID,
    cid: UUID,
    key: UUID,
    message: str,
    request_id: UUID,
    correlation_id: UUID,
    proposal_id: UUID | None = None,
) -> Lease | Recovery | Data:
    tid = uuid5(cid, str(key))
    async with transaction("agent", actor) as conn:
        row = await _load(conn, actor, cid, lock=True)
        now: datetime = (await conn.execute(select(func.clock_timestamp()))).scalar_one()
        t, c = turns.c, conversations.c
        if row["active_turn"] and row["lease_until"] <= now:
            # Fence the old worker before releasing the connection for reconciliation.
            deadline = now + LEASE
            await conn.execute(
                update(conversations).where(c.id == cid).values(lease_until=deadline)
            )
            return await _recovery(conn, row, deadline)
        state = ConversationState.model_validate(row["state"])
        pending = state.pending_action
        current = pending.proposal_id if pending and pending.expires > now.timestamp() else None
        existing = (await conn.execute(select(turns).where(t.id == tid))).mappings().first()
        if existing:
            if existing.message != message or existing.reply_to_proposal != proposal_id:
                raise ConversationError("idempotency_conflict")
            if existing.reply:
                if existing.proposal_id and (existing.proposal_id != current or row["active_turn"]):
                    raise ConversationError("stale_proposal")
                return dict(
                    turn_id=tid,
                    reply=existing.reply,
                    status=existing.status,
                    proposal_id=existing.proposal_id,
                )
        if row["active_turn"]:
            raise ConversationError("busy")
        decision = is_approval(message, row["state"].get("pending_action")) or is_decline(message)
        if proposal_id is not None and (proposal_id != current or not decision):
            raise ConversationError("stale_proposal")
        if decision and pending and proposal_id is None:
            raise ConversationError("stale_proposal")
        messages = await _messages(conn, cid, CONTEXT // 2)
        history = [
            dict(role=m["role"], content=m["content"])
            for m in messages
            if m["status"] == "completed"
        ]
        deadline = now + LEASE
        await conn.execute(
            insert(turns).values(
                id=tid,
                conversation_id=cid,
                message=message,
                reply_to_proposal=proposal_id,
                request_id=request_id,
                correlation_id=correlation_id,
                status="running",
            )
        )
        await conn.execute(
            update(conversations)
            .where(c.id == cid)
            # {} means planning, a validated Change means staged, and finish clears to NULL.
            .values(
                active_turn=tid,
                lease_until=deadline,
                expires_at=now + TTL,
                in_flight={},
                verified_result=None,
            )
        )
        return Lease(tid, cid, row["timezone"], state.as_data(), history, actor, deadline)
