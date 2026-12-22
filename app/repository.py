"""Bound SQLAlchemy statements. The caller owns the transaction and principal."""

from collections import defaultdict
from collections.abc import Sequence
from datetime import UTC, timedelta
from typing import Any
from uuid import UUID
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from sqlalchemy import BigInteger, RowMapping, delete, func, insert, literal, select, tuple_, update
from sqlalchemy.dialects.postgresql import ARRAY, TSTZRANGE, Range
from sqlalchemy.dialects.postgresql import UUID as PG_UUID
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncConnection

from app import schemas as s
from app.identity import USERS
from app.tables import (
    appointment_members as members,
)
from app.tables import (
    appointments,
    audit_events,
    operations,
    users,
)
from app.tables import participant_slots as slots


class StoredDataError(Exception):
    """A database record cannot be presented to the caller safely."""


async def known_users(conn: AsyncConnection, ids: set[UUID]) -> bool:
    if not ids.issubset(USERS.values()):
        return False
    stmt = select(users.c.id).where(users.c.id.in_(sorted(ids))).limit(len(ids))
    return len((await conn.execute(stmt)).all()) == len(ids)


async def workspace(conn: AsyncConnection, actor: UUID) -> s.Workspace:
    # Keep the caller on the first page even if their name sorts last.
    stmt = (
        select(users)
        .where(users.c.id.in_(list(USERS.values())))
        .order_by((users.c.id == actor).desc(), users.c.name, users.c.id)
        .limit(s.DIRECTORY_LIMIT)
    )
    rows = (await conn.execute(stmt)).mappings()
    people = [s.User.model_validate(row) for row in rows]
    if not people or people[0].id != actor:
        raise StoredDataError("Missing directory entry for authenticated user")
    return s.Workspace(me=people[0], users=people)


async def find_users(conn: AsyncConnection, query: str) -> s.Users:
    # Escape LIKE wildcards so a literal name search cannot become a directory dump.
    term = query.replace("!", "!!").replace("%", "!%").replace("_", "!_")
    stmt = (
        select(users)
        .where(users.c.id.in_(list(USERS.values())))
        .where(users.c.name.ilike(f"%{term}%", escape="!"))
        .order_by(users.c.name, users.c.id)
        .limit(s.DIRECTORY_LIMIT)
    )
    rows = (await conn.execute(stmt)).mappings()
    return s.Users(users=[s.User.model_validate(row) for row in rows])


async def available(
    conn: AsyncConnection, actor: UUID, ids: set[UUID], window: s.TimeWindow
) -> bool:
    period = Range(window.start_at, window.end_at, bounds="[)")
    stmt = (
        select(
            func.public.domesly_available(
                literal(sorted(ids), ARRAY(PG_UUID)), literal(period, TSTZRANGE)
            )
        )
        .where(users.c.id == actor)
        .limit(1)
    )
    return (await conn.scalar(stmt)) is True


async def _hydrate(conn: AsyncConnection, rows: Sequence[RowMapping]) -> list[s.Appointment]:
    """Fetch memberships in one bounded batch for locked parents and paginated reads."""
    if not rows:
        return []
    stmt = (
        select(members.c.appointment_id, users.c.id, users.c.name, members.c.role)
        .join_from(members, users)
        .where(members.c.appointment_id.in_([row["id"] for row in rows]))
        .order_by(users.c.name, users.c.id)
        .limit(len(rows) * (s.MAX_GUESTS + 1))
    )
    grouped: dict[UUID, list[s.Member]] = defaultdict(list)
    for attendee in await conn.execute(stmt):
        grouped[attendee.appointment_id].append(
            s.Member(id=attendee.id, name=attendee.name, role=attendee.role)
        )
    return [_appointment(row, grouped[row["id"]]) for row in rows]


def _appointment(row: RowMapping, attendees: list[s.Member]) -> s.Appointment:
    data = {name: row[name] for name in appointments.c.keys()}
    try:
        zone = ZoneInfo(row["timezone"])
        for field in ("start_at", "end_at"):
            data[field] = data[field].astimezone(zone)
    except (ZoneInfoNotFoundError, ValueError, OverflowError) as exc:
        # A stored zone can disappear after an environment or tzdata change.
        raise StoredDataError("Unable to convert stored appointment time") from exc
    attendees.sort(key=lambda member: member.role != "organizer")
    return s.Appointment(**data, members=attendees)


async def get_appointment(
    conn: AsyncConnection, appointment_id: UUID, actor_id: UUID, *, lock: bool = False
) -> s.Appointment | None:
    if lock:
        # Serialize changes on the parent before reading the roster.
        locked = (
            select(appointments)
            .where(appointments.c.id == appointment_id, appointments.c.organizer_id == actor_id)
            .limit(1)
            .with_for_update()
        )
        parents = (await conn.execute(locked)).mappings().all()
        return (await _hydrate(conn, parents))[0] if parents else None

    # RLS restricts both tables to meetings visible to the transaction actor.
    # Check membership again before exposing the single-statement snapshot.
    stmt = (
        select(appointments, members.c.user_id, members.c.role, users.c.name)
        .join_from(appointments, members)
        .join_from(members, users)
        .where(appointments.c.id == appointment_id)
        .order_by(users.c.name, users.c.id)
        .limit(s.MAX_GUESTS + 2)
    )
    rows = (await conn.execute(stmt)).mappings().all()
    if not any(row["user_id"] == actor_id for row in rows):
        return None
    attendees = [s.Member(id=row["user_id"], name=row["name"], role=row["role"]) for row in rows]
    return _appointment(rows[0], attendees)


async def visible_version(
    conn: AsyncConnection, appointment_id: UUID, actor_id: UUID
) -> int | None:
    """Authorize a history read or distinguish a guest from a nonparticipant."""
    stmt = (
        select(appointments.c.version)
        .join(members)
        .where(appointments.c.id == appointment_id, members.c.user_id == actor_id)
        .limit(1)
    )
    return await conn.scalar(stmt)


async def list_appointments(
    conn: AsyncConnection, actor_id: UUID, filters: s.ListAppointments
) -> s.Appointments:
    stmt = select(appointments).join(members).where(members.c.user_id == actor_id)
    if filters.start_at:
        # The database caps meetings at eight hours. Bound the indexed start
        # as well as checking overlap, so a current day skips older history.
        earliest = filters.start_at.astimezone(UTC) - s.MAX_DURATION
        stmt = stmt.where(
            appointments.c.start_at > earliest, appointments.c.end_at > filters.start_at
        )
    if filters.end_at:
        stmt = stmt.where(appointments.c.start_at < filters.end_at)
    if filters.status:
        stmt = stmt.where(appointments.c.status == filters.status)
    if position := filters.position:
        stmt = stmt.where(tuple_(appointments.c.start_at, appointments.c.id) > position)
    # Read one extra parent to detect a next page without counting matches.
    # Hydrate only the requested page, respecting the 2,100-row member bound.
    stmt = (
        stmt.order_by(appointments.c.start_at, appointments.c.id)
        .limit(filters.limit + 1)
        .offset(filters.offset)
    )
    rows = (await conn.execute(stmt)).mappings().all()
    page = rows[: filters.limit]
    cursor = None
    if len(rows) > filters.limit:
        cursor = s.calendar_cursor(page[-1]["start_at"], page[-1]["id"])
    return s.Appointments(appointments=await _hydrate(conn, page), next_cursor=cursor)


async def history(conn: AsyncConnection, request: s.History) -> s.Events:
    """Seek on the committed-version index so newer edits cannot shift later pages."""
    cols = audit_events.c
    stmt = (
        select(cols.tool, cols.actor_id, cols.created_at, cols.version, cols.changes)
        .where(cols.appointment_id == request.appointment_id, cols.status == "committed")
        .order_by(cols.version.desc())
        .limit(request.limit + 1)
    )
    if request.before_version is not None:
        stmt = stmt.where(cols.version < request.before_version)
    rows = (await conn.execute(stmt)).mappings().all()
    events = [s.Event.model_validate(row) for row in rows[: request.limit]]
    return s.Events(
        events=events,
        next_before_version=events[-1].version if len(rows) > request.limit else None,
    )


async def claim(
    conn: AsyncConnection, actor_id: UUID, operation_id: UUID, tool: str, fingerprint: str
) -> bool:
    # On a duplicate, PostgreSQL waits for the owner of this key to commit or roll
    # back. A fresh SELECT under READ COMMITTED then sees its committed result.
    stmt = (
        pg_insert(operations)
        .values(actor_id=actor_id, operation_id=operation_id, tool=tool, fingerprint=fingerprint)
        .on_conflict_do_nothing()
        .returning(operations.c.operation_id)
    )
    return (await conn.execute(stmt)).scalar_one_or_none() is not None


async def operation(conn: AsyncConnection, actor_id: UUID, operation_id: UUID) -> RowMapping | None:
    stmt = (
        select(operations.c.tool, operations.c.fingerprint, operations.c.result)
        .where(operations.c.actor_id == actor_id, operations.c.operation_id == operation_id)
        .limit(1)
    )
    return (await conn.execute(stmt)).mappings().first()


async def complete(
    conn: AsyncConnection, actor_id: UUID, operation_id: UUID, result: s.Appointment
) -> None:
    stmt = (
        update(operations)
        .where(operations.c.actor_id == actor_id, operations.c.operation_id == operation_id)
        .values(result=result.model_dump(mode="json"))
    )
    await conn.execute(stmt)


def reservation_keys(people: set[UUID], *windows: s.TimeWindow) -> list[int]:
    """Map each affected participant and UTC day to a transaction lock key.

    Eight-hour windows touch at most two UTC dates. A collision in the
    40-bit user prefix only serializes unrelated changes. The GiST exclusion
    constraint remains authoritative for the full UUID and exact timestamps.
    """
    days: set[int] = set()
    for window in windows:
        days.add(window.start_at.astimezone(UTC).toordinal())
        days.add((window.end_at.astimezone(UTC) - timedelta(microseconds=1)).toordinal())
    return sorted({((person.int >> 88) << 22) | day for person in people for day in days})


async def lock_reservations(
    conn: AsyncConnection, people: set[UUID], *windows: s.TimeWindow
) -> None:
    # Two concurrent GiST insertions can otherwise each wait for the other's
    # uncommitted candidate. All writers take keys in ascending order, in
    # one round trip. PostgreSQL releases them on commit or rollback.
    keys = reservation_keys(people, *windows)
    key = func.unnest(literal(keys, ARRAY(BigInteger))).column_valued("reservation_key")
    await conn.execute(select(func.pg_catalog.pg_advisory_xact_lock(key)).order_by(key))


async def book(conn: AsyncConnection, appointment_id: UUID, actor_id: UUID, args: s.Book) -> None:
    data = args.model_dump(include={"title", "start_at", "end_at", "timezone"})
    await conn.execute(
        insert(appointments).values(id=appointment_id, organizer_id=actor_id, **data)
    )
    roles = {user_id: "required" for user_id in args.member_ids}
    roles[actor_id] = "organizer"
    await add_members(conn, appointment_id, args, roles)


async def add_members(
    conn: AsyncConnection,
    appointment_id: UUID,
    window: s.TimeWindow,
    roles: dict[UUID, str],
) -> None:
    await lock_reservations(conn, set(roles), window)
    # Use a consistent order for contenders acquiring multiple calendar slots.
    pairs = [{"appointment_id": appointment_id, "user_id": key} for key in sorted(roles)]
    await conn.execute(
        insert(members), [{**pair, "role": roles[pair["user_id"]]} for pair in pairs]
    )
    await conn.execute(
        insert(slots),
        [{**pair, "start_at": window.start_at, "end_at": window.end_at} for pair in pairs],
    )


async def change_member(
    conn: AsyncConnection, appointment_id: UUID, user_id: UUID, role: str | None
) -> None:
    condition = (members.c.appointment_id == appointment_id) & (members.c.user_id == user_id)
    if role is None:
        await conn.execute(delete(members).where(condition))  # Cascades to exactly one slot.
    else:
        await conn.execute(update(members).where(condition).values(role=role))


async def revise(conn: AsyncConnection, appointment_id: UUID, **changes: Any) -> None:
    if changes.get("status") == "cancelled":
        await conn.execute(delete(slots).where(slots.c.appointment_id == appointment_id))
    # Updating start/end propagates to slots through their composite foreign key.
    stmt = (
        update(appointments)
        .where(appointments.c.id == appointment_id)
        .values(version=appointments.c.version + 1, **changes)
    )
    await conn.execute(stmt)
