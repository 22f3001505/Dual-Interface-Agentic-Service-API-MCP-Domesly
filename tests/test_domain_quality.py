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
    history.assert_awaited_once_with(connection, args.appointment_id)
    assert request.version == 3
    query = connection.scalar.await_args.args[0]
    assert list(query.selected_columns.keys()) == ["version"]
    assert {request.actor_id, args.appointment_id} <= set(query.compile().params.values())
    connection.execute.assert_not_awaited()

    connection.scalar.return_value = None
    with pytest.raises(scheduling.Rejected, match="not found"):
        await scheduling._read(connection, request, args)
    history.assert_awaited_once()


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
