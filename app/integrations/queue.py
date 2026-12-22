"""Single-host webhook spool. Deliver at least once using a stable partner key."""

import asyncio
import hashlib
import sqlite3
import time
from collections.abc import Callable
from contextlib import closing
from pathlib import Path
from typing import NamedTuple
from uuid import UUID, uuid4

from app.integrations.client import DeliveryError, PartnerClient

MAX_EVENTS = 10_000
RECEIPT_SECONDS = 86_400
LEASE_SECONDS = 60


class EventConflict(Exception):
    """An authenticated event reuses an existing identifier with different bytes."""


class QueueFull(Exception):
    """Reject intake rather than discard an outstanding delivery or replay receipt."""


class _Claim(NamedTuple):
    event_id: UUID
    payload: bytes
    attempt: int
    lease: str


class DeliveryQueue:
    """Use a private local directory shared by the service's workers."""

    def __init__(
        self, path: Path, *, max_attempts: int = 3, clock: Callable[[], float] = time.time
    ) -> None:
        if max_attempts < 1:
            raise ValueError("max_attempts must be positive")
        self._path = path
        self._clock = clock
        self._max_attempts = max_attempts
        self._gate = asyncio.Lock()

    async def _transaction[T](self, operation: Callable[[sqlite3.Connection], T]) -> T:
        def run() -> T:
            with closing(sqlite3.connect(self._path, timeout=1, autocommit=True)) as db:
                db.execute("PRAGMA secure_delete = ON")
                db.execute("BEGIN IMMEDIATE")
                db.execute(
                    """CREATE TABLE IF NOT EXISTS deliveries (
                        id TEXT PRIMARY KEY, digest BLOB NOT NULL, payload BLOB,
                        state TEXT NOT NULL, attempts INTEGER NOT NULL DEFAULT 0,
                        due REAL, lease TEXT, error_code TEXT, finished_at REAL
                    )"""
                )
                db.execute("CREATE INDEX IF NOT EXISTS by_due ON deliveries(due)")
                db.execute("CREATE INDEX IF NOT EXISTS by_finish ON deliveries(state,finished_at)")
                result = operation(db)
                db.execute("COMMIT")
                return result

        # Serialize local contenders before consuming a thread. SQLite serializes processes.
        async with self._gate:
            return await asyncio.to_thread(run)

    async def enqueue(self, event_id: UUID, payload: bytes) -> bool:
        if len(payload) > 65_536:
            raise ValueError("Webhook exceeds 64 KiB")

        def insert(db: sqlite3.Connection) -> bool:
            now = self._clock()
            db.execute(
                "DELETE FROM deliveries WHERE state='delivered' AND finished_at<=?",
                (now - RECEIPT_SECONDS,),
            )
            digest = hashlib.sha256(payload).digest()
            row = db.execute(
                "SELECT digest FROM deliveries WHERE id=?", (str(event_id),)
            ).fetchone()
            if row:
                if row[0] != digest:
                    raise EventConflict
                return False
            if db.execute("SELECT count(*) FROM deliveries").fetchone()[0] >= MAX_EVENTS:
                raise QueueFull
            db.execute(
                "INSERT INTO deliveries(id,digest,payload,state,due) VALUES (?,?,?,'pending',?)",
                (str(event_id), digest, payload, now),
            )
            return True

        return await self._transaction(insert)

    async def status(self, event_id: UUID) -> str | None:
        def lookup(db: sqlite3.Connection) -> str | None:
            row = db.execute("SELECT state FROM deliveries WHERE id=?", (str(event_id),)).fetchone()
            return str(row[0]) if row else None

        return await self._transaction(lookup)

    async def dead_letters(self, offset: int = 0) -> list[tuple[str, str]]:
        """List a page of IDs and stable error codes, newest first."""

        if not 0 <= offset < MAX_EVENTS:
            raise ValueError("Invalid dead-letter offset")

        def recent(db: sqlite3.Connection) -> list[tuple[str, str]]:
            return db.execute(
                "SELECT id,error_code FROM deliveries WHERE state='dead' "
                "ORDER BY finished_at DESC, rowid DESC LIMIT 100 OFFSET ?",
                (offset,),
            ).fetchall()

        return await self._transaction(recent)

    async def redrive(self, event_id: UUID) -> bool:
        """Only an explicit operator action can reset a dead letter's attempt budget."""

        def reset(db: sqlite3.Connection) -> bool:
            result = db.execute(
                "UPDATE deliveries SET state='pending', attempts=0, due=max(?,coalesce(due,0)), "
                "error_code=NULL, finished_at=NULL "
                "WHERE id=? AND state='dead'",
                (self._clock(), str(event_id)),
            )
            return result.rowcount == 1

        return await self._transaction(reset)

    def _claim(self, db: sqlite3.Connection) -> _Claim | None:
        now = self._clock()
        # Interrupted deliveries count toward the same budget as explicit failures.
        db.execute(
            "UPDATE deliveries SET state='dead', due=NULL, lease=NULL, finished_at=?, "
            "error_code='lease_expired' WHERE due<=? AND attempts>=? AND state IN ('pending','processing')",
            (now, now, self._max_attempts),
        )
        row = db.execute(
            "SELECT id,payload,attempts FROM deliveries WHERE due<=? "
            "AND state IN ('pending','processing') ORDER BY due LIMIT 1",
            (now,),
        ).fetchone()
        if not row:
            return None
        lease = str(uuid4())
        db.execute(
            "UPDATE deliveries SET state='processing', attempts=attempts+1, lease=?, due=? "
            "WHERE id=?",
            (lease, now + LEASE_SECONDS, row[0]),
        )
        return _Claim(UUID(row[0]), row[1], row[2] + 1, lease)

    async def run_one(self, client: PartnerClient) -> bool:
        """Attempt one due delivery. Never hold a transaction across a partner request."""
        claim = await self._transaction(self._claim)
        if not claim:
            return False
        state, code, due = "delivered", None, None
        try:
            await client.deliver(claim.event_id, claim.payload)
        except DeliveryError as exc:
            code = exc.code
            if exc.retryable and claim.attempt < self._max_attempts:
                state = "pending"
                delay = min(60, 2 ** min(claim.attempt - 1, 6))
                due = self._clock() + max(delay, exc.retry_after)
            else:
                state = "dead"
                # An operator can reset the attempt budget, not the partner's cooldown.
                if exc.retry_after:
                    due = self._clock() + exc.retry_after

        def finish(db: sqlite3.Connection) -> None:
            # The token fences late acknowledgements, even after manual redrive.
            finished = self._clock() if state != "pending" else None
            db.execute(
                "UPDATE deliveries SET state=?, due=?, error_code=?, lease=NULL, finished_at=?, "
                "payload=CASE WHEN ?='delivered' THEN NULL ELSE payload END WHERE id=? AND lease=?",
                (state, due, code, finished, state, str(claim.event_id), claim.lease),
            )

        await self._transaction(finish)
        return True
