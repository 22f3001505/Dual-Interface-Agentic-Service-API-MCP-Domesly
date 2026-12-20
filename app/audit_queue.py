"""Durable overflow for read and failure audits. Never queue business writes."""

import asyncio
import json
import os
import sqlite3
from collections import defaultdict
from collections.abc import Iterator
from contextlib import closing, contextmanager
from datetime import UTC, datetime
from typing import Any, Literal
from uuid import UUID

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.exc import SQLAlchemyError

from app.db import transaction
from app.tables import audit_events

PATH = os.getenv("DOMESLY_AUDIT_PATH")
MAX_PENDING = 10_000
BATCH_SIZE = 64
_enqueue_gate = asyncio.Lock()
type Status = Literal["read", "rejected", "unknown"]


class Outcome(BaseModel):
    """Only these fields may cross the disk boundary, in either direction."""

    model_config = ConfigDict(extra="forbid", strict=True)
    id: UUID
    created_at: AwareDatetime = Field(default_factory=lambda: datetime.now(UTC))
    actor_id: UUID
    request_id: UUID
    correlation_id: UUID
    conversation_id: UUID | None
    operation_id: UUID | None
    appointment_id: UUID | None
    version: int | None = Field(ge=1, le=2**31 - 1)
    source: str = Field(pattern=r"^[a-z_]{1,12}$")
    tool: str = Field(pattern=r"^[a-z_]{1,64}$")
    status: Status
    error_code: str | None = Field(pattern=r"^[a-z_]{1,64}$")
    duration_ms: int = Field(ge=0, le=2**31 - 1)


@contextmanager
def _store() -> Iterator[sqlite3.Connection]:
    assert PATH
    # Each operation runs in its own thread with a short lock wait. Keep SQLite
    # transactions entirely separate from network calls and PostgreSQL locks.
    with closing(sqlite3.connect(PATH, timeout=0.5, autocommit=True)) as db:
        db.execute("PRAGMA secure_delete = ON")
        db.execute(
            "CREATE TABLE IF NOT EXISTS pending (id TEXT PRIMARY KEY, "
            "payload TEXT NOT NULL CHECK(length(payload) <= 2048), blocked INTEGER DEFAULT 0)"
        )
        yield db


def _enqueue(event: Outcome) -> bool:
    with _store() as db:
        # A single statement makes the size check atomic across replicas.
        result = db.execute(
            "INSERT INTO pending (id, payload) SELECT ?, ? WHERE (SELECT count(*) FROM pending) < ?",
            (str(event.id), event.model_dump_json(), MAX_PENDING),
        )
        return result.rowcount == 1


async def defer(event: Outcome) -> str:
    if not PATH:
        return "disabled"
    try:
        # Serialize local writers before using the thread pool. SQLite still
        # arbitrates concurrent processes sharing the same local Docker volume.
        async with asyncio.timeout(1), _enqueue_gate:
            return "queued" if await asyncio.to_thread(_enqueue, event) else "full"
    except (sqlite3.Error, OSError):
        return "unavailable"


def _batch() -> list[Outcome]:
    batch: list[Outcome] = []
    with _store() as db:
        rows = db.execute(
            "SELECT id, payload FROM pending WHERE blocked=0 ORDER BY rowid LIMIT ?", (BATCH_SIZE,)
        ).fetchall()
        for key, payload in rows:
            try:
                event = Outcome.model_validate_json(payload)
                if str(event.id) != key:
                    raise ValueError
            except ValueError:
                # Preserve malformed data for inspection without blocking later events.
                db.execute("UPDATE pending SET blocked=1 WHERE id=?", (key,))
                print(json.dumps({"event": "audit_queue_quarantined"}))
                continue
            batch.append(event)
    return batch


def _acknowledge(events: list[Outcome]) -> None:
    with _store() as db:
        db.execute("BEGIN IMMEDIATE")
        db.executemany("DELETE FROM pending WHERE id=?", [(str(event.id),) for event in events])
        db.execute("COMMIT")


async def drain() -> int:
    events = await asyncio.to_thread(_batch)
    if not events:
        return 0
    by_actor: dict[UUID, list[Outcome]] = defaultdict(list)
    for event in events:
        by_actor[event.actor_id].append(event)
    for actor, group in by_actor.items():
        # A timeout can hide a successful commit. The original event UUID
        # deduplicates that case, parallel drains and crashes before local deletion.
        rows: list[dict[str, Any]] = [dict(event.model_dump(), changes={}) for event in group]
        async with transaction("writer", actor) as conn:
            await conn.execute(insert(audit_events).values(rows).on_conflict_do_nothing())
    await asyncio.to_thread(_acknowledge, events)
    return len(events)


async def maintain() -> None:
    if not PATH:
        return
    delay = 0.0
    while True:
        await asyncio.sleep(delay)
        try:
            async with asyncio.timeout(3):
                count = await drain()
            if count:
                print(json.dumps({"event": "audit_queue_drained", "count": count}))
            delay = 0.1 if count == BATCH_SIZE else 2.0
        except (sqlite3.Error, SQLAlchemyError, OSError):
            delay = min(30.0, max(1.0, delay * 2))
            print(json.dumps({"event": "audit_queue_retry", "delay_s": delay}))
