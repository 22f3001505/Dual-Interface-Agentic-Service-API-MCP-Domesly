"""Real SQLite overflow storage with simulated writer failures and commit ambiguity."""

import asyncio
import json
import sqlite3
from contextlib import asynccontextmanager
from pathlib import Path
from unittest.mock import AsyncMock
from uuid import UUID, uuid4

import pytest

from app import audit_queue as queue
from app import scheduling, schemas


@pytest.fixture(autouse=True)
def storage(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    path = tmp_path / "pending.db"
    monkeypatch.setattr(queue, "PATH", str(path))
    monkeypatch.setattr(queue, "_enqueue_gate", asyncio.Lock())
    return path


def outcome() -> queue.Outcome:
    audit = scheduling.Audit("find_users", uuid4(), uuid4(), uuid4(), uuid4(), "mcp")
    return queue.Outcome(**audit.fields(), status="read", error_code=None)


async def test_unknown_commit_replays_the_same_id_time_and_actor_only(
    monkeypatch: pytest.MonkeyPatch, storage: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    actor, request = uuid4(), uuid4()
    direct, replay = AsyncMock(), AsyncMock()

    @asynccontextmanager
    async def connection(role: str, subject: UUID):
        assert (role, subject) == ("writer", actor)
        yield direct
        raise OSError("Lost commit acknowledgement with sensitive text")

    monkeypatch.setattr(scheduling, "transaction", connection)
    result = await scheduling.execute(
        "find_users",
        {"query": "", "extra": "sensitive"},
        actor_id=actor,
        request_id=request,
        correlation_id=uuid4(),
        conversation_id=uuid4(),
        source="mcp",
    )
    assert not result.ok and result.status_code == 422
    attempted = direct.execute.await_args.args[0].compile().params
    (event,) = queue._batch()
    assert dict(event.model_dump(), changes={}) == attempted
    assert event.request_id == request
    assert b"sensitive" not in storage.read_bytes()
    log = capsys.readouterr().out
    assert "sensitive" not in log and json.loads(log)["queue"] == "queued"

    @asynccontextmanager
    async def restored(role: str, subject: UUID):
        assert (role, subject) == ("writer", actor)
        yield replay

    monkeypatch.setattr(queue, "transaction", restored)
    assert await queue.drain() == 1
    assert await queue.drain() == 0
    command = replay.execute.await_args.args[0].compile()
    assert "ON CONFLICT DO NOTHING" in str(command)
    assert command.params == {key + "_m0": value for key, value in attempted.items()}


async def test_successful_read_outlives_audit_timeout(monkeypatch: pytest.MonkeyPatch) -> None:
    @asynccontextmanager
    async def read_only(role: str, subject: UUID):
        if role == "writer":
            await asyncio.Event().wait()
        yield object()

    monkeypatch.setattr(scheduling, "transaction", read_only)
    monkeypatch.setattr(scheduling, "_AUDIT_TIMEOUT_SECONDS", 0.01)
    monkeypatch.setattr(scheduling, "_read", AsyncMock(return_value=schemas.Users(users=[])))
    result = await scheduling.execute(
        "find_users",
        {"query": "Rahul"},
        actor_id=uuid4(),
        request_id=uuid4(),
        correlation_id=uuid4(),
        conversation_id=None,
        source="api",
    )
    assert result.ok
    (event,) = queue._batch()
    assert event.status == "read" and event.error_code is None


async def test_request_cancellation_defers_completed_read_then_propagates(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    @asynccontextmanager
    async def cancelled(role: str, subject: UUID):
        yield AsyncMock()
        raise asyncio.CancelledError

    monkeypatch.setattr(scheduling, "transaction", cancelled)
    audit = scheduling.Audit("get_appointment", uuid4(), uuid4(), uuid4(), None, "api")
    audit.appointment_id = uuid4()
    audit.version = 3
    with pytest.raises(asyncio.CancelledError):
        await scheduling._record_outcome(audit, "read")
    (event,) = queue._batch()
    assert (event.appointment_id, event.version) == (audit.appointment_id, 3)


async def test_replay_survives_partial_commit_and_local_ack_failure(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    events = [outcome(), outcome()]
    for event in events:
        assert await queue.defer(event) == "queued"
    attempts = []

    @asynccontextmanager
    async def writer(role: str, actor: UUID):
        assert role == "writer"
        conn = AsyncMock()
        yield conn
        values = conn.execute.await_args.args[0].compile().params
        assert actor == values["actor_id_m0"]
        attempts.append(values["id_m0"])
        if len(attempts) == 2:
            raise OSError("commit failed")

    monkeypatch.setattr(queue, "transaction", writer)
    with pytest.raises(OSError):
        await queue.drain()
    assert queue._batch() == events

    def fail_ack(batch):
        raise sqlite3.OperationalError("disk full")

    with monkeypatch.context() as local:
        local.setattr(queue, "_acknowledge", fail_ack)
        with pytest.raises(sqlite3.OperationalError):
            await queue.drain()
    assert await queue.drain() == 2
    assert attempts == [event.id for event in events] * 3
    assert not queue._batch()


async def test_atomic_cap_and_local_storage_failure(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(queue, "MAX_PENDING", 4)
    results = await asyncio.gather(*(queue.defer(outcome()) for _ in range(12)))
    assert results.count("queued") == 4
    assert results.count("full") == 8
    assert len(queue._batch()) == 4
    monkeypatch.setattr(queue, "PATH", str(Path(queue.PATH).parent))
    assert await queue.defer(outcome()) == "unavailable"


def test_malformed_records_are_quarantined_without_blocking_following_rows(
    capsys: pytest.CaptureFixture[str],
) -> None:
    event = outcome()
    invalid = outcome().model_copy(update={"status": "committed"})
    with queue._store() as db:
        db.executemany(
            "INSERT INTO pending (id, payload) VALUES (?,?)",
            [
                (str(uuid4()), "sensitive malformed data"),
                (str(invalid.id), invalid.model_dump_json()),
                (str(event.id), event.model_copy(update={"tool": "\0"}).model_dump_json()),
                (str(uuid4()), event.model_dump_json()),
            ],
        )
    good = outcome()
    assert queue._enqueue(good)
    assert queue._batch() == queue._batch() == [good]
    log = capsys.readouterr().out
    assert "sensitive" not in log
    assert log.count("audit_queue_quarantined") == 4


async def test_worker_backs_off_and_resumes_on_recovery(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    delays = []

    async def record(delay):
        delays.append(delay)
        if len(delays) == 4:
            raise asyncio.CancelledError

    monkeypatch.setattr(queue.asyncio, "sleep", record)
    monkeypatch.setattr(
        queue, "drain", AsyncMock(side_effect=[TimeoutError(), queue.BATCH_SIZE, 0])
    )
    with pytest.raises(asyncio.CancelledError):
        await queue.maintain()
    assert delays == [0, 1, 0.1, 2]
    log = capsys.readouterr().out
    assert "audit_queue_retry" in log and "audit_queue_drained" in log
