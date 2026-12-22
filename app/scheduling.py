"""The sole scheduling entry point for REST and MCP."""

import asyncio
import hashlib
import json
import time
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any
from uuid import UUID, uuid4

from pydantic import BaseModel, ValidationError
from sqlalchemy import insert
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncConnection

from app import audit_queue
from app import repository as repo
from app import schemas as s
from app.db import transaction
from app.query_guard import UnsafeRead
from app.tables import audit_events

_SCHEDULE = {"start_at", "end_at", "timezone"}
_AUDIT_TIMEOUT_SECONDS = 0.5


class Rejected(Exception):
    def __init__(self, status: int, code: str, message: str):
        super().__init__(message)
        self.status = status
        self.code = code


@dataclass
class Audit:
    tool: str
    actor_id: UUID
    request_id: UUID
    correlation_id: UUID
    conversation_id: UUID | None
    source: str
    started: float = field(default_factory=time.monotonic)
    operation_id: UUID | None = None
    appointment_id: UUID | None = None
    version: int | None = None
    changes: dict[str, Any] = field(default_factory=dict)

    def fields(self) -> dict[str, Any]:
        # Never copy a request, title, search term, exception text, member name or token.
        return {
            "id": uuid4(),
            "tool": self.tool,
            "actor_id": self.actor_id,
            "request_id": self.request_id,
            "correlation_id": self.correlation_id,
            "conversation_id": self.conversation_id,
            "source": self.source,
            "operation_id": self.operation_id,
            "appointment_id": self.appointment_id,
            "version": self.version,
            "duration_ms": round(1000 * (time.monotonic() - self.started)),
        }

    async def record(self, conn: AsyncConnection, status: str) -> None:
        # Transition fields belong only to the mutation transaction.
        await conn.execute(
            insert(audit_events).values(**self.fields(), changes=self.changes, status=status)
        )


def _fingerprint(tool: str, args: s.Book | s.ExistingMutation) -> str:
    # HTTP/MCP retries may use equivalent offsets, omit defaults or reorder guests.
    data = args.model_dump(mode="json", exclude={"operation_id"})
    if isinstance(args, s.TimeWindow):
        data["start_at"] = args.start_at.astimezone(UTC).isoformat()
        data["end_at"] = args.end_at.astimezone(UTC).isoformat()
    if isinstance(args, s.Book):
        data["member_ids"].sort()
    canonical = json.dumps([tool, data], sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode()).hexdigest()


def _future(window: s.TimeWindow) -> None:
    if window.start_at <= datetime.now(UTC):
        raise Rejected(422, "validation", "Choose a future start time.")


def _participants(actor: UUID, guests: list[UUID]) -> set[UUID]:
    if actor in guests:
        raise Rejected(422, "validation", "The organizer is included automatically.")
    return {actor, *guests}


def _require_upcoming(current: s.Appointment) -> None:
    if current.status != "scheduled" or current.start_at <= datetime.now(UTC):
        raise Rejected(409, "invalid_state", "Only upcoming scheduled appointments can change.")


def _authorize_change(current: s.Appointment, actor_id: UUID, args: s.ExistingMutation) -> None:
    if current.organizer_id != actor_id:
        raise Rejected(403, "forbidden", "Only the organizer can change this appointment.")
    if args.expected_version is not None and current.version != args.expected_version:
        raise Rejected(
            409, "version_conflict", "Appointment changed. Read it again before editing."
        )
    _require_upcoming(current)


def _member_change(
    current: s.Appointment, args: s.AddMember | s.RemoveMember | s.UpdateMember
) -> dict[str, Any]:
    if args.user_id == current.organizer_id:
        raise Rejected(409, "invalid_state", "The organizer cannot be changed.")
    previous = next((m.role for m in current.members if m.id == args.user_id), None)
    if isinstance(args, s.AddMember):
        if previous:
            raise Rejected(409, "invalid_state", "Already attending this appointment.")
        if len(current.members) >= s.MAX_GUESTS + 1:
            raise Rejected(409, "invalid_state", "Member limit reached.")
    elif not previous:
        raise Rejected(404, "not_found", "No such member in this appointment.")
    role = None if isinstance(args, s.RemoveMember) else args.role
    if previous == role:
        raise Rejected(409, "invalid_state", "That role is already assigned.")
    return {"user_id": str(args.user_id), "old_role": previous, "new_role": role}


async def _change(
    conn: AsyncConnection, audit: Audit, current: s.Appointment, args: s.ExistingMutation
) -> None:
    _authorize_change(current, audit.actor_id, args)
    changes: dict[str, Any] = {}
    if isinstance(args, s.Cancel):
        changes["status"] = "cancelled"
        audit.changes = {"old_status": current.status, "new_status": "cancelled"}
    elif isinstance(args, s.Reschedule):
        _future(args)
        if (
            args.timezone == current.timezone
            and args.start_at.astimezone(UTC) == current.start_at.astimezone(UTC)
            and args.end_at.astimezone(UTC) == current.end_at.astimezone(UTC)
        ):
            raise Rejected(409, "invalid_state", "The appointment already uses this schedule.")
        await repo.lock_reservations(conn, {member.id for member in current.members}, current, args)
        changes = args.model_dump(include=_SCHEDULE)
        audit.changes = {"before": current.model_dump(mode="json", include=_SCHEDULE)}
    elif isinstance(args, (s.AddMember, s.RemoveMember, s.UpdateMember)):
        audit.changes = _member_change(current, args)
        if isinstance(args, s.AddMember):
            if not await repo.known_users(conn, {args.user_id}):
                raise Rejected(404, "not_found", "Unknown user.")
            await repo.add_members(conn, current.id, current, {args.user_id: args.role})
        else:
            await repo.change_member(conn, current.id, args.user_id, audit.changes["new_role"])
    else:
        raise Rejected(422, "validation", "Unknown mutation.")
    await repo.revise(conn, current.id, **changes)


def _snapshot(result: Any) -> s.Appointment:
    # A claim and its result commit together. A visible key without its snapshot
    # remains reserved after the operator's retention pass.
    if result is None:
        raise Rejected(
            410,
            "operation_expired",
            "This operation committed. Its saved result expired. Check your calendar before acting.",
        )
    return s.Appointment.model_validate(result)


async def _mutate(
    conn: AsyncConnection, audit: Audit, args: s.Book | s.ExistingMutation
) -> s.Appointment:
    actor = audit.actor_id
    digest = _fingerprint(audit.tool, args)
    if not await repo.claim(conn, actor, args.operation_id, audit.tool, digest):
        prior = await repo.operation(conn, actor, args.operation_id)
        if not prior or prior["fingerprint"] != digest:
            raise Rejected(409, "idempotency_conflict", "Key already used for a different request.")
        cached = _snapshot(prior["result"])
        audit.appointment_id, audit.version = cached.id, cached.version
        await audit.record(conn, "replayed")
        return cached

    # Check time and version after checking for a committed retry. A valid replay
    # remains valid even after the appointment has changed or its start has passed.
    current = None
    if isinstance(args, s.Book):
        _future(args)
        if not await repo.known_users(conn, _participants(actor, args.member_ids)):
            raise Rejected(404, "not_found", "Unknown member.")
        appointment_id = uuid4()
        audit.appointment_id = appointment_id
        await repo.book(conn, appointment_id, actor, args)
    else:
        appointment_id = args.appointment_id
        current = await repo.get_appointment(conn, appointment_id, actor, lock=True)
        if current is None:
            if await repo.visible_version(conn, appointment_id, actor) is not None:
                raise Rejected(403, "forbidden", "Only the organizer can change this appointment.")
            raise Rejected(404, "not_found", "Appointment not found.")
        await _change(conn, audit, current, args)

    result = await repo.get_appointment(conn, appointment_id, actor)
    if result is None:
        raise Rejected(503, "unavailable", "Unable to verify the appointment.")
    # Use the verified calendar's local timestamps for history even when the
    # caller submitted equivalent UTC values.
    if isinstance(args, s.Book):
        audit.changes = result.model_dump(mode="json", include=_SCHEDULE)
        audit.changes.update(status=result.status, guest_count=len(result.members) - 1)
    elif isinstance(args, s.Reschedule):
        audit.changes["after"] = result.model_dump(mode="json", include=_SCHEDULE)
    audit.version = result.version
    await repo.complete(conn, actor, args.operation_id, result)
    await audit.record(conn, "committed")

    # Any write can wait on a lock. Recheck both the original and proposed
    # starts after the final await, while the entire transaction can roll back.
    if current is not None:
        _require_upcoming(current)
    if isinstance(args, s.TimeWindow):
        _future(args)
    return result


async def _read(conn: AsyncConnection, audit: Audit, args: BaseModel) -> BaseModel:
    actor = audit.actor_id
    if isinstance(args, s.GetWorkspace):
        return await repo.workspace(conn, actor)
    if isinstance(args, s.FindUsers):
        return await repo.find_users(conn, args.query)
    if isinstance(args, s.ListAppointments):
        return await repo.list_appointments(conn, actor, args)
    if isinstance(args, s.Availability):
        _future(args)
        ids = _participants(actor, args.member_ids)
        if not await repo.known_users(conn, ids):
            raise Rejected(404, "not_found", "Unknown member.")
        return s.Available(available=await repo.available(conn, actor, ids, args))
    if isinstance(args, s.GetOperation):
        row = await repo.operation(conn, actor, args.operation_id)
        if not row:
            raise Rejected(404, "not_found", "No committed operation with this ID.")
        return s.Operation(status="committed", tool=row["tool"], result=_snapshot(row["result"]))
    if isinstance(args, s.History):
        audit.version = await repo.visible_version(conn, args.appointment_id, actor)
        if audit.version is None:
            raise Rejected(404, "not_found", "Appointment not found.")
        return await repo.history(conn, args)
    if isinstance(args, s.GetAppointment):
        item = await repo.get_appointment(conn, args.appointment_id, actor)
        if not item:
            raise Rejected(404, "not_found", "Appointment not found.")
        audit.version = item.version
        if isinstance(args, s.ListMembers):
            return s.Members(members=item.members)
        return item
    raise Rejected(422, "validation", "Unknown query.")


async def _record_outcome(
    audit: Audit, status: audit_queue.Status, error_code: str | None = None
) -> bool:
    """Return whether the writer or local queue acknowledged this event ID."""
    fields = audit.fields()
    if status != "read":
        fields["version"] = None
    event = audit_queue.Outcome(**fields, status=status, error_code=error_code)
    try:
        async with (
            asyncio.timeout(_AUDIT_TIMEOUT_SECONDS),
            transaction("writer", audit.actor_id) as conn,
        ):
            await conn.execute(insert(audit_events).values(**event.model_dump(), changes={}))
    except (SQLAlchemyError, OSError, asyncio.CancelledError) as exc:
        queue_status = await audit_queue.defer(event)
        print(
            json.dumps(
                {
                    "event": "audit_unavailable",
                    "queue": queue_status,
                    "request_id": str(audit.request_id),
                    "source": audit.source,
                    "tool": audit.tool,
                    "status": status,
                    "error_code": error_code,
                }
            )
        )
        if isinstance(exc, asyncio.CancelledError):
            raise
        return queue_status == "queued"
    return True


def _db_error(exc: Exception) -> Rejected:
    state = getattr(getattr(exc, "orig", None), "sqlstate", None)
    if state == "40P01":
        return Rejected(
            503, "unavailable", "Concurrent update rolled back. Retry with the same key."
        )
    if state == "23P01":
        return Rejected(409, "conflict", "Calendar conflict. Check availability again.")
    return Rejected(503, "unavailable", "Outcome unavailable. Check operation status before retry.")


async def execute(
    tool: str,
    arguments: dict[str, Any],
    *,
    actor_id: UUID,
    request_id: UUID,
    correlation_id: UUID,
    conversation_id: UUID | None,
    source: str,
) -> s.Result:
    model = s.INPUTS.get(tool)
    audit = Audit(
        tool if model else "unknown", actor_id, request_id, correlation_id, conversation_id, source
    )
    try:
        if not model:
            raise Rejected(422, "validation", "Unknown tool.")
        try:
            args = model.model_validate(arguments)
        except ValidationError:
            raise Rejected(422, "validation", "Invalid arguments. Check the tool schema.") from None

        if isinstance(args, s.GetOperation):
            audit.operation_id = args.operation_id
        if isinstance(args, s.GetAppointment):
            audit.appointment_id = args.appointment_id

        result: BaseModel
        if isinstance(args, (s.Book, s.ExistingMutation)):
            async with transaction("writer", actor_id) as conn:
                result = await _mutate(conn, audit, args)
        else:
            async with transaction("reader", actor_id) as conn:
                result = await _read(conn, audit, args)
            if not await _record_outcome(audit, "read"):
                # Withhold private results unless at least one audit store confirmed receipt.
                return s.Result(
                    ok=False,
                    status_code=503,
                    error=s.Error(code="unavailable", message="Read unavailable. Try again later."),
                )
        return s.Result(ok=True, data=result.model_dump(mode="json"))
    except Rejected as exc:
        # A late rejection rolls back the tentative version and its history.
        audit.version = None
        audit.changes = {}
        failure = exc
    except UnsafeRead:
        failure = Rejected(403, "forbidden", "Read prohibited by database policy.")
    except (SQLAlchemyError, OSError, ValidationError, repo.StoredDataError) as exc:
        # Client schema failures were handled above. A malformed stored result
        # cannot verify a committed outcome and must never be returned as success.
        failure = _db_error(exc)

    # Record rejection only after the failed mutation transaction has rolled back.
    status: audit_queue.Status = "unknown" if failure.status == 503 else "rejected"
    await _record_outcome(audit, status, failure.code)
    return s.Result(
        ok=False,
        status_code=failure.status,
        error=s.Error(code=failure.code, message=str(failure)),
    )
