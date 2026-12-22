"""Exercise the disk spool using independent workers and a controllable clock."""

import asyncio
import sqlite3
from contextlib import closing
from pathlib import Path
from unittest.mock import AsyncMock, call
from uuid import uuid4

import pytest

from app.integrations import queue
from app.integrations.client import DeliveryError, PartnerClient
from app.integrations.queue import DeliveryQueue, EventConflict, QueueFull


async def test_concurrent_acceptance_and_bounded_receipts(tmp_path: Path, monkeypatch):
    path = tmp_path / "spool.db"
    now = 100.0
    first, second = [DeliveryQueue(path, clock=lambda: now) for _ in range(2)]
    key, other = uuid4(), uuid4()
    payload = b'{"event":"one"}'
    monkeypatch.setattr(queue, "MAX_EVENTS", 1)
    assert await first.status(key) is None
    assert sorted(
        await asyncio.gather(first.enqueue(key, payload), second.enqueue(key, payload))
    ) == [False, True]
    with pytest.raises(EventConflict):
        await first.enqueue(key, b"different")
    with pytest.raises(QueueFull):
        await second.enqueue(other, b"new")

    client = AsyncMock(spec=PartnerClient)
    assert await first.run_one(client)
    assert await second.status(key) == "delivered"
    with closing(sqlite3.connect(path)) as db:
        assert db.execute("SELECT payload FROM deliveries").fetchone() == (None,)
    assert not await second.enqueue(key, payload)
    assert not await second.redrive(key)
    with pytest.raises(EventConflict):
        await first.enqueue(key, b"changed")
    now += queue.RECEIPT_SECONDS
    assert await second.enqueue(other, b"new")
    assert await second.status(key) is None
    client.deliver.assert_awaited_once_with(key, payload)


async def test_retry_schedule_survives_restart_then_explicit_redrive(tmp_path: Path):
    path = tmp_path / "spool.db"
    now = 0.0
    key, other = uuid4(), uuid4()
    spool = DeliveryQueue(path, clock=lambda: now)
    client = AsyncMock(spec=PartnerClient)
    failure = DeliveryError("upstream_unavailable", retryable=True)
    client.deliver.side_effect = [
        DeliveryError("rate_limited", retryable=True, retry_after=17),
        None,
        failure,
        failure,
        None,
    ]
    assert await spool.enqueue(key, b"data")
    assert await spool.run_one(client)
    assert not await spool.redrive(key)
    assert await spool.enqueue(other, b"next")
    assert await spool.run_one(client)
    assert await spool.status(other) == "delivered"

    spool = DeliveryQueue(path, clock=lambda: now)
    now = 16
    assert await spool.status(key) == "pending"
    assert not await spool.run_one(client)
    now = 17
    assert await spool.run_one(client)
    now = 18
    assert not await spool.run_one(client)
    now = 19
    assert await spool.run_one(client)
    assert await spool.status(key) == "dead"
    now += 2 * queue.RECEIPT_SECONDS
    assert not await spool.run_one(client)
    assert not await spool.enqueue(key, b"data")
    assert await spool.redrive(key)
    assert not await spool.redrive(key)
    assert await spool.run_one(client)
    assert await spool.status(key) == "delivered"
    attempt = call(key, b"data")
    assert client.deliver.await_args_list == [
        attempt,
        call(other, b"next"),
        attempt,
        attempt,
        attempt,
    ]


async def test_expired_worker_cannot_ack_another_workers_delivery(tmp_path: Path):
    now = 0.0
    first, second = [DeliveryQueue(tmp_path / "relay.db", clock=lambda: now) for _ in range(2)]
    key = uuid4()
    assert await first.enqueue(key, b"data")
    started = asyncio.Event()
    release = asyncio.Event()

    async def stall(*args):
        started.set()
        await release.wait()

    slow, fast = AsyncMock(spec=PartnerClient), AsyncMock(spec=PartnerClient)
    slow.deliver.side_effect = stall
    fast.deliver.side_effect = DeliveryError("rejected", retryable=False)
    async with asyncio.timeout(5), asyncio.TaskGroup() as group:
        group.create_task(first.run_one(slow))
        await started.wait()
        assert await second.status(key) == "processing"
        assert not await second.run_one(fast)
        now += queue.LEASE_SECONDS
        assert await second.run_one(fast)
        assert await second.status(key) == "dead"
        release.set()

    assert await first.status(key) == "dead"
    assert slow.deliver.await_args == fast.deliver.await_args == call(key, b"data")


async def test_interrupted_final_attempt_expires_to_dead_letter(tmp_path: Path):
    now = 0.0
    key = uuid4()
    spool = DeliveryQueue(tmp_path / "spool.db", clock=lambda: now, max_attempts=1)
    client = AsyncMock(spec=PartnerClient)
    client.deliver.side_effect = asyncio.CancelledError
    assert await spool.enqueue(key, b"data")
    with pytest.raises(asyncio.CancelledError):
        await spool.run_one(client)
    now += queue.LEASE_SECONDS
    assert not await spool.run_one(client)
    assert await spool.status(key) == "dead"
    assert await spool.dead_letters() == [(str(key), "lease_expired")]
    client.deliver.assert_awaited_once()


async def test_operator_view_returns_only_recent_dead_ids_and_codes(tmp_path: Path):
    now = 0.0
    spool = DeliveryQueue(tmp_path / "spool.db", clock=lambda: now)
    client = AsyncMock(spec=PartnerClient)
    client.deliver.side_effect = DeliveryError("rejected", retryable=False)
    keys = [uuid4() for _ in range(101)]
    for key in keys:
        now += 1
        assert await spool.enqueue(key, b"private event body")
        assert await spool.run_one(client)
    assert await spool.dead_letters() == [(str(key), "rejected") for key in reversed(keys[1:])]
    assert await spool.dead_letters(100) == [(str(keys[0]), "rejected")]
    with pytest.raises(ValueError):
        await spool.dead_letters(-1)
    assert await spool.redrive(keys[0])
    now += 1
    assert await spool.run_one(client)
    assert (await spool.dead_letters())[0] == (str(keys[0]), "rejected")
    assert await spool.redrive(keys[0])
    assert (await spool.dead_letters())[0] == (str(keys[-1]), "rejected")


async def test_invalid_limits_and_unavailable_storage(tmp_path: Path):
    with pytest.raises(ValueError):
        DeliveryQueue(tmp_path, max_attempts=0)
    spool = DeliveryQueue(tmp_path)
    with pytest.raises(ValueError):
        await spool.enqueue(uuid4(), bytes(65_537))
    with pytest.raises(sqlite3.OperationalError):
        await spool.enqueue(uuid4(), b"payload")


async def test_final_throttle_survives_redrive_and_restart(tmp_path: Path):
    now = 100.0
    path = tmp_path / "spool.db"
    key = uuid4()
    spool = DeliveryQueue(path, max_attempts=1, clock=lambda: now)
    client = AsyncMock(spec=PartnerClient)
    client.deliver.side_effect = [
        DeliveryError("rate_limited", retryable=True, retry_after=30),
        None,
    ]
    assert await spool.enqueue(key, b"data")
    assert await spool.run_one(client)
    assert await spool.status(key) == "dead"
    assert await spool.redrive(key)
    spool = DeliveryQueue(path, clock=lambda: now)
    now = 129.99
    assert not await spool.run_one(client)
    now = 130
    assert await spool.run_one(client)
    assert await spool.status(key) == "delivered"
    assert client.deliver.await_count == 2


async def test_elapsed_cooldown_does_not_automatically_redrive(tmp_path: Path):
    now = 100.0
    spool = DeliveryQueue(tmp_path / "relay.db", max_attempts=1, clock=lambda: now)
    key = uuid4()
    client = AsyncMock(spec=PartnerClient)
    client.deliver.side_effect = DeliveryError("rate_limited", retryable=True, retry_after=2)
    await spool.enqueue(key, b"data")
    await spool.run_one(client)
    now += 3
    assert not await spool.run_one(client)
    assert await spool.dead_letters() == [(str(key), "rate_limited")]
