"""Pure scheduling policies and transaction-boundary failures, without a running database."""

import json
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, Mock
from uuid import uuid4
from zoneinfo import ZoneInfo

import pytest
from pydantic import ValidationError
from sqlalchemy.exc import OperationalError

from app import scheduling
from app import schemas as s
from app.query_guard import UnsafeRead
from app.scheduling import Rejected

START = datetime.now(UTC) + timedelta(days=30)
END = START + timedelta(minutes=30)
OWNER, GUEST = uuid4(), uuid4()


@pytest.fixture
def appointment() -> s.Appointment:
    return s.Appointment(
        id=uuid4(),
        title="Planning",
        organizer_id=OWNER,
        start_at=START,
        end_at=END,
        timezone="UTC",
        status="scheduled",
        members=[
            s.Member(id=OWNER, name="Alice", role="organizer"),
            s.Member(id=GUEST, name="Sam", role="required"),
        ],
        version=2,
    )


@pytest.mark.parametrize(
    "bad_input",
    [
        {"organizer_id": str(OWNER)},
        {"title": "  "},
        {"title": "A\x00B"},
        {"title": "x" * 161},
        {"operation_id": "bad-id"},
        {"start_at": "2030-02-01T09:00:00"},
        {"start_at": int(START.timestamp())},
        {"start_at": str(int(START.timestamp()))},
        {"start_at": "2030-02-01T09:00:00+01:90"},
        {"timezone": "Europe"},
        {"timezone": "Etc/UTC\x00"},
        {"timezone": "Unknown/Timezone"},
        {"timezone": "../etc"},
        {"end_at": START + timedelta(seconds=299)},
        {"end_at": START + timedelta(hours=8, seconds=1)},
        {"end_at": START - timedelta(minutes=5)},
        {"member_ids": [GUEST, GUEST]},
        {"member_ids": [uuid4() for _ in range(21)]},
    ],
)
def test_invalid_booking_fields(bad_input: dict) -> None:
    values = dict(
        operation_id=uuid4(), title="Planning", start_at=START, end_at=END, timezone="UTC"
    )
    with pytest.raises(ValidationError):
        s.Book.model_validate(values | bad_input)


@pytest.mark.parametrize("minutes", [5, 480])
def test_inclusive_duration_bounds(minutes: int) -> None:
    window = s.TimeWindow(
        start_at=START, end_at=START + timedelta(minutes=minutes), timezone="Asia/Kolkata"
    )
    scheduling._future(window)


def test_explicit_dst_offsets_distinguish_repeated_hour_and_reject_gap() -> None:
    repeated = s.TimeWindow.model_validate(
        {
            "start_at": "2030-11-03T01:30:00-04:00",
            "end_at": "2030-11-03T01:30:00-05:00",
            "timezone": "America/New_York",
        }
    )
    assert repeated.end_at - repeated.start_at == timedelta(hours=1)
    with pytest.raises(ValidationError, match="offset"):
        s.TimeWindow.model_validate(
            {
                "start_at": "2030-03-10T02:15:00-05:00",
                "end_at": "2030-03-10T03:45:00-04:00",
                "timezone": "America/New_York",
            }
        )


def test_past_booking_rejected_by_policy_after_validation() -> None:
    then = datetime.now(UTC) - timedelta(days=1)
    with pytest.raises(Rejected, match="future"):
        scheduling._future(
            s.TimeWindow(start_at=then, end_at=then + timedelta(minutes=10), timezone="UTC")
        )


@pytest.mark.parametrize(
    "filters",
    [
        {"limit": True},
        {"limit": 101},
        {"offset": -1},
        {"offset": 10001},
        {"status": "pending"},
        {"start_at": END, "end_at": START},
    ],
)
def test_rejects_invalid_filters(filters: dict) -> None:
    with pytest.raises(ValidationError):
        s.ListAppointments.model_validate(filters)


def test_idempotency_canonicalizes_equivalent_arguments_and_preserves_intent() -> None:
    args = s.Book(
        operation_id=uuid4(),
        title="T",
        member_ids=[uuid4(), uuid4()],
        start_at=START,
        end_at=END,
        timezone="Asia/Kolkata",
    )
    retry = args.model_copy(deep=True)
    retry.member_ids.reverse()
    retry.start_at = START.astimezone(ZoneInfo(args.timezone))
    retry.end_at = END.astimezone(ZoneInfo(args.timezone))
    fingerprint = scheduling._fingerprint("book_appointment", args)
    assert scheduling._fingerprint("book_appointment", retry) == fingerprint
    assert scheduling._fingerprint("another_tool", retry) != fingerprint
    retry.title = "Different title"
    assert scheduling._fingerprint("book_appointment", retry) != fingerprint


def test_organizer_version_and_state_gates(appointment: s.Appointment) -> None:
    args = s.Cancel(operation_id=uuid4(), appointment_id=appointment.id, expected_version=2)
    scheduling._authorize_change(appointment, OWNER, args)
    with pytest.raises(Rejected, match="organizer"):
        scheduling._authorize_change(appointment, GUEST, args)
    appointment.version += 1
    with pytest.raises(Rejected, match="changed"):
        scheduling._authorize_change(appointment, OWNER, args)
    args.expected_version = None
    appointment.status = "cancelled"
    with pytest.raises(Rejected, match="scheduled"):
        scheduling._authorize_change(appointment, OWNER, args)
    appointment.status = "scheduled"
    appointment.start_at = datetime.now(UTC) - timedelta(minutes=1)
    with pytest.raises(Rejected, match="upcoming"):
        scheduling._authorize_change(appointment, OWNER, args)


def test_member_transitions_and_capacity(appointment: s.Appointment) -> None:
    target = s.ExistingMutation(operation_id=uuid4(), appointment_id=appointment.id).model_dump()
    with pytest.raises(Rejected, match="organizer"):
        scheduling._member_change(appointment, s.RemoveMember(**target, user_id=OWNER))
    with pytest.raises(Rejected, match="Already"):
        scheduling._member_change(appointment, s.AddMember(**target, user_id=GUEST))
    with pytest.raises(Rejected, match="No such member"):
        scheduling._member_change(appointment, s.RemoveMember(**target, user_id=uuid4()))
    with pytest.raises(Rejected, match="already assigned"):
        scheduling._member_change(
            appointment, s.UpdateMember(**target, user_id=GUEST, role="required")
        )
    updated = scheduling._member_change(
        appointment, s.UpdateMember(**target, user_id=GUEST, role="optional")
    )
    assert updated == {"old_role": "required", "new_role": "optional", "user_id": str(GUEST)}
    removed = scheduling._member_change(appointment, s.RemoveMember(**target, user_id=GUEST))
    assert removed["old_role"] == "required" and removed["new_role"] is None
    new_guest = s.AddMember(**target, user_id=uuid4())
    added = scheduling._member_change(appointment, new_guest)
    assert added["old_role"] is None and added["new_role"] == "required"
    appointment.members.extend(
        s.Member(id=uuid4(), name="guest", role="optional") for _ in range(s.MAX_GUESTS - 1)
    )
    with pytest.raises(Rejected, match="limit"):
        scheduling._member_change(appointment, new_guest)


async def test_database_unavailability_does_not_expose_arguments_or_claim_success(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture
) -> None:
    unavailable = OperationalError("sensitive SQL", {}, RuntimeError("credentials"))
    monkeypatch.setattr(scheduling, "transaction", Mock(side_effect=unavailable))
    result = await scheduling.execute(
        "cancel_appointment",
        {"appointment_id": uuid4(), "operation_id": uuid4()},
        actor_id=OWNER,
        request_id=uuid4(),
        correlation_id=uuid4(),
        conversation_id=None,
        source="mcp",
    )
    assert not result.ok and result.status_code == 503
    assert result.error is not None and result.error.code == "unavailable"
    output = capsys.readouterr().out + result.model_dump_json()
    assert "sensitive" not in output and "credentials" not in output


@pytest.mark.parametrize(
    "field,bad",
    [
        ("organizer_id", str(uuid4())),
        ("version", True),
        ("timezone", "Europe"),
        ("members", []),
    ],
)
def test_invalid_tool_snapshots_rejected(
    appointment: s.Appointment, field: str, bad: object
) -> None:
    raw = appointment.model_dump(mode="json")
    with pytest.raises(ValidationError):
        s.Appointment.model_validate(raw | {field: bad})


def test_duplicate_member_snapshot_rejected(appointment: s.Appointment) -> None:
    raw = appointment.model_dump(mode="json")
    raw["members"].append(raw["members"][-1])
    with pytest.raises(ValidationError):
        s.Appointment.model_validate(raw)


async def test_rejected_read_is_audited_without_echoing_sql(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    reader, writer = MagicMock(), MagicMock()
    reader.begin.return_value.__aenter__.return_value.execute = AsyncMock(
        side_effect=UnsafeRead("sensitive SQL")
    )
    write = AsyncMock()
    writer.begin.return_value.__aenter__.return_value.execute = write
    monkeypatch.setattr(
        scheduling,
        "transaction",
        lambda role, actor: {"writer": writer, "reader": reader}[role].begin(),
    )
    request_id = uuid4()
    result = await scheduling.execute(
        "find_users",
        {"query": "private input"},
        actor_id=OWNER,
        request_id=request_id,
        correlation_id=uuid4(),
        conversation_id=None,
        source="mcp",
    )
    assert not result.ok and result.status_code == 403
    assert "sensitive SQL" not in result.model_dump_json()
    write.assert_awaited_once()
    assert write.await_args is not None
    params = write.await_args.args[0].compile().params
    assert params["request_id"] == request_id and params["status"] == "rejected"
    assert params["error_code"] == "forbidden"
    assert "sensitive SQL" not in str(params) and "private input" not in str(params)


@pytest.mark.parametrize("queue_status", ["queued", "disabled", "unavailable", "full"])
async def test_read_requires_durable_queue_during_audit_writer_outage(
    queue_status: str,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
) -> None:
    path = tmp_path if queue_status == "unavailable" else tmp_path / "pending.db"
    queue = scheduling.audit_queue
    monkeypatch.setattr(queue, "PATH", None if queue_status == "disabled" else str(path))
    if queue_status == "full":
        monkeypatch.setattr(queue, "MAX_PENDING", 0)

    @asynccontextmanager
    async def transaction(role, actor):
        if role == "writer":
            raise OperationalError("credentials", {}, RuntimeError("database offline"))
        yield object()

    monkeypatch.setattr(scheduling, "transaction", transaction)
    users = s.Users(users=[s.User(id=GUEST, name="Private guest", timezone="UTC")])
    monkeypatch.setattr(scheduling, "_read", AsyncMock(return_value=users))
    request_id = uuid4()
    result = await scheduling.execute(
        "find_users",
        {"query": "private query"},
        actor_id=OWNER,
        request_id=request_id,
        correlation_id=uuid4(),
        conversation_id=None,
        source="rest",
    )
    if queue_status == "queued":
        assert result.ok and result.data == users.model_dump(mode="json")
        (event,) = queue._batch()
        assert event.status == "read" and event.request_id == request_id
        assert b"Private guest" not in path.read_bytes()
    else:
        assert not result.ok and result.status_code == 503 and not result.data
        assert result.error and result.error.code == "unavailable"
        assert "Private guest" not in result.model_dump_json()
    log = capsys.readouterr().out
    entry = json.loads(log)
    assert entry["event"] == "audit_unavailable" and entry["request_id"] == str(request_id)
    assert entry["queue"] == queue_status and entry["status"] == "read"
    assert "private query" not in log and "credentials" not in log and "Private guest" not in log
