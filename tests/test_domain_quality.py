"""Regression checks for clock boundaries, audit availability and conflicting edits."""

import asyncio
import json
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock
from uuid import UUID, uuid4
from zoneinfo import ZoneInfo

import httpx
import pytest
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client
from pydantic import ValidationError
from sqlalchemy import create_mock_engine

from app import repository, scheduling
from app import schemas as s
from app.query_guard import validate_read


@pytest.mark.parametrize(
    "zone,start",
    [
        ("America/New_York", datetime(2030, 3, 10, 2, 15)),
        ("Europe/London", datetime(2030, 3, 31, 1, 15)),
    ],
)
def test_native_nonexistent_local_time_is_rejected(zone: str, start: datetime) -> None:
    local = start.replace(tzinfo=ZoneInfo(zone))
    with pytest.raises(ValidationError, match="offset"):
        s.TimeWindow(start_at=local, end_at=local + timedelta(minutes=90), timezone=zone)


def test_filter_uses_absolute_instants_during_a_repeated_hour() -> None:
    first = datetime(2030, 11, 3, 1, 30, tzinfo=ZoneInfo("America/New_York"))
    second = first.replace(fold=1)
    s.ListAppointments(start_at=first, end_at=second)
    with pytest.raises(ValidationError, match="End must follow start"):
        s.ListAppointments(start_at=second, end_at=first)


def test_reject_schedule_that_cannot_round_trip_in_the_requested_zone() -> None:
    # The UTC timestamps fit the schema, but the local end crosses into year 9999.
    with pytest.raises(ValidationError, match="outside supported range"):
        s.TimeWindow(
            start_at=datetime(9998, 12, 31, 18, tzinfo=UTC),
            end_at=datetime(9998, 12, 31, 19, tzinfo=UTC),
            timezone="Asia/Kolkata",
        )


def audit(tool: str) -> scheduling.Audit:
    return scheduling.Audit(tool, uuid4(), uuid4(), uuid4(), None, "mcp")


def meeting_at(owner: UUID, start: datetime) -> s.Appointment:
    return s.Appointment(
        id=uuid4(),
        organizer_id=owner,
        title="Review",
        start_at=start,
        end_at=start + timedelta(minutes=30),
        timezone="UTC",
        status="scheduled",
        members=[s.Member(id=owner, name="Alice", role="organizer")],
        version=1,
    )


@pytest.mark.parametrize(
    "tool,expires,code",
    [
        ("book_appointment", "proposed", "validation"),
        ("reschedule_appointment", "proposed", "validation"),
        ("reschedule_appointment", "original", "invalid_state"),
        ("cancel_appointment", "original", "invalid_state"),
        ("add_meeting_member", "original", "invalid_state"),
        ("update_meeting_member", "original", "invalid_state"),
        ("remove_meeting_member", "original", "invalid_state"),
    ],
)
async def test_start_reached_while_writing_rolls_back(
    monkeypatch: pytest.MonkeyPatch, tool: str, expires: str, code: str
) -> None:
    owner = uuid4()
    deadline = datetime(2030, 1, 1, tzinfo=UTC)
    later = deadline + timedelta(hours=2)
    clock = MagicMock()
    clock.now.return_value = deadline - timedelta(seconds=1)
    monkeypatch.setattr(scheduling, "datetime", clock)

    original = meeting_at(owner, deadline if expires == "original" else later)
    proposed = original.model_copy(update={"version": 2})
    args: dict[str, object] = {"operation_id": uuid4()}
    if tool == "book_appointment":
        proposed = meeting_at(owner, deadline)
        args["title"] = proposed.title
    else:
        args["appointment_id"] = original.id
    if tool == "reschedule_appointment":
        proposed.start_at = deadline if expires == "proposed" else later
        proposed.end_at = proposed.start_at + timedelta(minutes=30)
    if tool in {"book_appointment", "reschedule_appointment"}:
        args.update(proposed.model_dump(include={"start_at", "end_at", "timezone"}))
    elif tool == "cancel_appointment":
        proposed.status = "cancelled"
    else:
        guest = s.Member(id=uuid4(), name="Sam", role="required")
        args["user_id"] = guest.id
        if tool != "add_meeting_member":
            original.members = [*original.members, guest]
        if tool == "update_meeting_member":
            args["role"] = "optional"
            guest = guest.model_copy(update={"role": "optional"})
        if tool != "remove_meeting_member":
            proposed.members = [*proposed.members, guest]

    repo = AsyncMock(spec=repository)
    repo.claim.return_value = repo.known_users.return_value = True
    repo.get_appointment.side_effect = (
        [proposed] if tool == "book_appointment" else [original, proposed]
    )
    monkeypatch.setattr(scheduling, "repo", repo)
    committed = []

    @asynccontextmanager
    async def transaction(role: str, actor: UUID) -> AsyncIterator[AsyncMock]:
        assert role == "writer" and actor == owner
        conn = AsyncMock()

        # Simulate even the last write waiting on a lock until the exact start.
        async def write(statement) -> None:
            clock.now.return_value = deadline

        conn.execute.side_effect = write
        yield conn
        # Only a successful transaction reaches this point.
        committed.append(conn.execute.await_args.args[0].compile().params)

    monkeypatch.setattr(scheduling, "transaction", transaction)
    result = await scheduling.execute(
        tool,
        args,
        actor_id=owner,
        request_id=uuid4(),
        correlation_id=uuid4(),
        conversation_id=None,
        source="mcp",
    )
    repo.complete.assert_awaited_once()
    assert not result.ok and result.error and result.error.code == code
    assert len(committed) == 1 and committed[0]["status"] == "rejected"
    assert committed[0]["version"] is None and committed[0]["changes"] == {}


async def test_committed_booking_replays_after_start(monkeypatch: pytest.MonkeyPatch) -> None:
    request = audit("book_appointment")
    meeting = meeting_at(request.actor_id, datetime(2000, 1, 1, tzinfo=UTC))
    args = s.Book(
        operation_id=uuid4(),
        title=meeting.title,
        timezone=meeting.timezone,
        start_at=meeting.start_at,
        end_at=meeting.end_at,
    )
    repo = AsyncMock(spec=repository)
    repo.claim.return_value = False
    repo.operation.return_value = {
        "fingerprint": scheduling._fingerprint(request.tool, args),
        "result": meeting.model_dump(mode="json"),
    }
    monkeypatch.setattr(scheduling, "repo", repo)
    conn = AsyncMock()
    assert await scheduling._mutate(conn, request, args) == meeting
    repo.book.assert_not_awaited()
    assert conn.execute.await_args.args[0].compile().params["status"] == "replayed"


async def test_maximum_calendar_page_uses_two_bounded_queries() -> None:
    owner = uuid4()
    participants = [uuid4() for _ in range(s.MAX_GUESTS)] + [owner]
    meetings = []
    attendees: list[SimpleNamespace] = []
    for index in range(100):
        meeting = uuid4()
        start = datetime(2100, 1, 1, tzinfo=UTC) + timedelta(hours=index)
        meetings.append(
            {
                "id": meeting,
                "title": "Agenda",
                "status": "scheduled",
                "version": 1,
                "start_at": start,
                "end_at": start + timedelta(minutes=30),
                "timezone": "UTC",
                "organizer_id": owner,
            }
        )
        attendees.extend(
            SimpleNamespace(
                appointment_id=meeting,
                id=person,
                name=f"Member {number:02d}",
                role="organizer" if person == owner else "required",
            )
            for number, person in enumerate(participants)
        )
    first = MagicMock()
    # One extra row advertises another page. Its roster must stay out of this batch.
    first.mappings.return_value.all.return_value = [*meetings, {"id": uuid4()}]
    connection = AsyncMock()
    connection.execute.side_effect = [first, attendees]
    page = await repository.list_appointments(connection, owner, s.ListAppointments(limit=100))
    assert len(page.appointments) == 100
    assert page.next_cursor is not None
    assert s.ListAppointments(cursor=page.next_cursor).position == (
        meetings[-1]["start_at"],
        meetings[-1]["id"],
    )
    assert all(
        len(item.members) == 21 and item.members[0].id == owner for item in page.appointments
    )
    assert connection.execute.await_count == 2
    dialect = create_mock_engine("postgresql+psycopg://", MagicMock()).dialect
    for call, limit in zip(connection.execute.await_args_list, (101, 2100), strict=True):
        query = call.args[0].compile(dialect=dialect, compile_kwargs={"render_postcompile": True})
        validate_read(str(query), query.params)
        assert limit in query.params.values()


def test_cursor_encodes_the_instant_without_rounding_or_wall_time_ambiguity() -> None:
    zone = ZoneInfo("America/New_York")
    start = datetime(2030, 11, 3, 1, 30, 0, 321789, tzinfo=zone, fold=1)
    meeting = uuid4()
    cursor = s.calendar_cursor(start, meeting)
    assert s.ListAppointments(cursor=cursor).position == (start.astimezone(UTC), meeting)
    assert cursor != s.calendar_cursor(start.replace(fold=0), meeting)
    with pytest.raises(ValidationError, match="nonzero offset"):
        s.ListAppointments(cursor=cursor, offset=1)


@pytest.mark.parametrize("cursor", ["", "v1." + "A" * 31, "v1." + "f" * 32, "v1." + "!" * 32])
def test_invalid_or_out_of_range_cursors_are_rejected(cursor: str) -> None:
    with pytest.raises(ValidationError):
        s.ListAppointments(cursor=cursor)


async def test_history_authorizes_without_hydrating_member_details(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    request = audit("appointment_history")
    connection = AsyncMock()
    connection.scalar.return_value = 3
    history = AsyncMock(return_value=s.Events(events=[]))
    monkeypatch.setattr(repository, "history", history)
    args = s.History(appointment_id=uuid4())
    await scheduling._read(connection, request, args)
    history.assert_awaited_once_with(connection, args)
    assert request.version == 3
    query = connection.scalar.await_args.args[0]
    assert list(query.selected_columns.keys()) == ["version"]
    assert {request.actor_id, args.appointment_id} <= set(query.compile().params.values())
    connection.execute.assert_not_awaited()

    connection.scalar.return_value = None
    with pytest.raises(scheduling.Rejected, match="not found"):
        await scheduling._read(connection, request, args)
    history.assert_awaited_once()


async def test_workspace_is_a_bounded_reader_query_for_the_authenticated_user(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    request = audit("get_workspace")
    actor = s.User(id=request.actor_id, name="Zoe", timezone="America/New_York")
    colleague = s.User(id=uuid4(), name="Lee", timezone="Asia/Seoul")
    monkeypatch.setattr(
        repository, "USERS", {person.name: person.id for person in (actor, colleague)}
    )
    conn = AsyncMock()
    rows = MagicMock()
    conn.execute.return_value = rows
    rows.mappings.return_value = [actor.model_dump(), colleague.model_dump()]
    result = await scheduling._read(conn, request, s.GetWorkspace())
    assert result == s.Workspace(me=actor, users=[actor, colleague])
    conn.execute.assert_awaited_once()
    dialect = create_mock_engine("postgresql+psycopg://", MagicMock()).dialect
    stmt = conn.execute.await_args.args[0].compile(
        dialect=dialect, compile_kwargs={"render_postcompile": True}
    )
    validate_read(str(stmt), stmt.params)
    assert {actor.id, colleague.id, s.DIRECTORY_LIMIT} == set(stmt.params.values())

    rows.mappings.return_value = [colleague.model_dump()]
    with pytest.raises(repository.StoredDataError):
        await scheduling._read(conn, request, s.GetWorkspace())
    with pytest.raises(ValidationError):
        s.Workspace(me=actor, users=[colleague])
    with pytest.raises(ValidationError):
        s.Workspace(me=actor, users=[actor, actor])


@pytest.mark.parametrize(
    "zone,start",
    [
        ("Region/Obsolete", datetime(2031, 1, 1, tzinfo=UTC)),
        ("../private", datetime(2031, 1, 1, tzinfo=UTC)),
        ("Asia/Kolkata", datetime(9999, 12, 31, 23, tzinfo=UTC)),
    ],
)
async def test_unreadable_stored_times_are_audited_after_the_read_ends(
    zone: str, start: datetime, monkeypatch: pytest.MonkeyPatch
) -> None:
    appointment, actor = uuid4(), uuid4()
    stored = meeting_at(actor, datetime(2031, 1, 1, tzinfo=UTC)).model_dump(exclude={"members"})
    stored.update(
        id=appointment, timezone=zone, start_at=start, end_at=start + timedelta(minutes=30)
    )
    rows = MagicMock()
    rows.mappings.return_value.all.return_value = [
        {**stored, "user_id": actor, "role": "organizer", "name": "Alice"}
    ]
    reader, writer = AsyncMock(), AsyncMock()
    reader.execute.return_value = rows
    active = False

    @asynccontextmanager
    async def transaction(role: str, subject: UUID) -> AsyncIterator[AsyncMock]:
        nonlocal active
        assert not active and subject == actor
        active = True
        try:
            yield {"reader": reader, "writer": writer}[role]
        finally:
            active = False

    monkeypatch.setattr(scheduling, "transaction", transaction)
    result = await scheduling.execute(
        "get_appointment",
        {"appointment_id": appointment},
        actor_id=actor,
        request_id=uuid4(),
        correlation_id=uuid4(),
        conversation_id=None,
        source="api",
    )
    assert not result.ok and result.status_code == 503
    assert result.error and result.error.code == "unavailable"
    writer.execute.assert_awaited_once()
    params = writer.execute.await_args.args[0].compile().params
    assert params["status"] == "unknown" and params["appointment_id"] == appointment
    assert zone not in str(params) + result.model_dump_json()


@pytest.mark.parametrize("writer_fault", ["timeout", "offline"])
async def test_validation_result_survives_fault_in_audit_writer(
    writer_fault: str, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    @asynccontextmanager
    async def writer(role: str, actor: UUID) -> AsyncIterator[None]:
        assert role == "writer"
        if writer_fault == "offline":
            raise OSError("private details")
        await asyncio.Event().wait()
        yield

    monkeypatch.setattr(scheduling.audit_queue, "PATH", None)
    monkeypatch.setattr(scheduling, "_AUDIT_TIMEOUT_SECONDS", 0.01)
    monkeypatch.setattr(scheduling, "transaction", writer)
    request_id = uuid4()
    async with asyncio.timeout(1):
        response = await scheduling.execute(
            "find_users",
            {"query": "", "extra": "private query"},
            actor_id=uuid4(),
            request_id=request_id,
            correlation_id=uuid4(),
            conversation_id=None,
            source="mcp",
        )
    assert not response.ok and response.status_code == 422
    log = capsys.readouterr().out
    assert "private" not in log
    assert json.loads(log) == {
        "event": "audit_unavailable",
        "queue": "disabled",
        "request_id": str(request_id),
        "source": "mcp",
        "tool": "find_users",
        "status": "rejected",
        "error_code": "validation",
    }


@pytest.mark.parametrize("fault", ["invalid_snapshot", "connection_lost"])
async def test_unverifiable_operation_returns_a_sanitized_503(
    fault: str, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    conn = AsyncMock()

    @asynccontextmanager
    async def transaction(role: str, actor: UUID) -> AsyncIterator[AsyncMock]:
        if role == "reader" and fault == "connection_lost":
            raise OSError("private details")
        yield conn

    monkeypatch.setattr(scheduling, "transaction", transaction)
    monkeypatch.setattr(
        repository,
        "operation",
        AsyncMock(return_value={"tool": "book_appointment", "result": {"title": "private title"}}),
    )
    result = await scheduling.execute(
        "get_operation_status",
        {"operation_id": uuid4()},
        actor_id=uuid4(),
        request_id=uuid4(),
        correlation_id=uuid4(),
        conversation_id=None,
        source="api",
    )
    assert not result.ok and result.status_code == 503
    assert result.error and result.error.code == "unavailable"
    conn.execute.assert_awaited_once()
    params = conn.execute.await_args.args[0].compile().params
    assert params["status"] == "unknown"
    assert "private" not in str(params) + result.model_dump_json() + capsys.readouterr().out


@pytest.mark.integration
async def test_rest_and_mcp_racing_the_same_version_commit_one_move(
    api_url: str, mcp_url: str, headers: dict[str, str], user_ids: dict[str, str]
) -> None:
    start = datetime(2300, 1, 1, tzinfo=UTC) + timedelta(days=uuid4().int % 30_000)

    def window(hours: int) -> dict[str, str]:
        at = start + timedelta(hours=hours)
        return {
            "start_at": at.isoformat(),
            "end_at": (at + timedelta(minutes=30)).isoformat(),
            "timezone": "Asia/Kolkata",
        }

    async with (
        httpx.AsyncClient(headers=headers, trust_env=False, timeout=10) as client,
        streamable_http_client(mcp_url, http_client=client) as (read, write, _),
        ClientSession(read, write) as session,
    ):
        await session.initialize()
        response = await client.post(
            f"{api_url}/appointments",
            json={"title": "Concurrent edit", "member_ids": [user_ids["Sam"]], **window(0)},
            headers={"Idempotency-Key": str(uuid4())},
        )
        assert response.status_code == 201, response.text
        original = response.json()
        path = f"{api_url}/appointments/{UUID(original['id'])}"
        rest_key, mcp_key = str(uuid4()), str(uuid4())
        try:
            rest, mcp = await asyncio.gather(
                client.patch(
                    path + "/reschedule?expected_version=1",
                    json=window(1),
                    headers={"Idempotency-Key": rest_key},
                ),
                session.call_tool(
                    "reschedule_appointment",
                    {
                        "operation_id": mcp_key,
                        "appointment_id": original["id"],
                        "expected_version": 1,
                        **window(2),
                    },
                ),
            )
            assert mcp.structuredContent
            if rest.status_code == 200:
                assert mcp.isError and mcp.structuredContent["error"]["code"] == "version_conflict"
                winner, losing_key, hour = rest.json(), mcp_key, 1
            else:
                assert (
                    rest.status_code == 409 and rest.json()["error"]["code"] == "version_conflict"
                )
                assert not mcp.isError
                winner, losing_key, hour = mcp.structuredContent["data"], rest_key, 2
            assert winner["version"] == 2 and winner["members"] == original["members"]
            assert (await client.get(path)).json() == winner
            assert (await client.get(f"{api_url}/operations/{losing_key}")).status_code == 404
            events = (await client.get(path + "/history")).json()["events"]
            assert [event["version"] for event in events] == [2, 1]
            for field in window(0):
                assert events[1]["changes"][field] == original[field]
                assert events[0]["changes"]["before"][field] == original[field]
                assert events[0]["changes"]["after"][field] == winner[field]
            for index in (0, 1, 2):
                availability = await client.post(
                    f"{api_url}/availability/check",
                    json={**window(index), "member_ids": [user_ids["Sam"]]},
                )
                assert availability.json() == {"available": index != hour}
        finally:
            await client.post(path + "/cancel", headers={"Idempotency-Key": str(uuid4())})


def test_reservation_locks_order_unique_keys_for_the_exact_utc_days():
    a, b = uuid4(), uuid4()

    def window(start, end):
        return s.TimeWindow(start_at=start, end_at=end, timezone="Asia/Kolkata")

    upto_midnight = window("2040-06-21T05:00:00+05:30", "2040-06-21T05:30:00+05:30")
    from_midnight = window("2040-06-21T05:30:00+05:30", "2040-06-21T06:00:00+05:30")
    across = window("2040-06-21T05:15:00+05:30", "2040-06-21T05:45:00+05:30")
    locks = repository.reservation_keys
    assert set(locks({a}, upto_midnight)).isdisjoint(locks({a}, from_midnight))
    both = locks({a, b}, across)
    assert len(both) == 4 and both == sorted(set(both))
    assert both == locks({b, a}, from_midnight, upto_midnight)
    assert set(locks({a}, from_midnight)) < set(both)
    assert all(0 <= key < 2**63 for key in both)


def test_database_deadlock_is_not_proof_of_an_occupied_slot():
    exc = Exception()
    exc.orig = SimpleNamespace(sqlstate="40P01")
    failure = scheduling._db_error(exc)
    assert failure.status == 503 and failure.code == "unavailable"
    assert "same key" in str(failure)


async def test_single_snapshot_includes_the_whole_roster_only_for_members() -> None:
    owner, guest = uuid4(), uuid4()
    stored = meeting_at(owner, datetime(2031, 1, 1, tzinfo=UTC)).model_dump(exclude={"members"})
    rows = MagicMock()
    rows.mappings.return_value.all.return_value = [
        {**stored, "user_id": guest, "role": "optional", "name": "Alice"},
        {**stored, "user_id": owner, "role": "organizer", "name": "Sam"},
    ]
    conn = AsyncMock()
    conn.execute.return_value = rows
    result = await repository.get_appointment(conn, stored["id"], guest)
    conn.execute.assert_awaited_once()
    assert result and [m.id for m in result.members] == [owner, guest]
    dialect = create_mock_engine("postgresql+psycopg://", MagicMock()).dialect
    stmt = conn.execute.await_args.args[0].compile(dialect=dialect)
    validate_read(str(stmt), stmt.params)
    assert await repository.get_appointment(conn, stored["id"], uuid4()) is None
