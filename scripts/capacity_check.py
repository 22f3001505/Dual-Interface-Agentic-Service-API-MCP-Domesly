"""Bounded REST concurrency sweep and agent admission burst on fresh replicas."""

import asyncio
import json
import subprocess
from collections import Counter, defaultdict
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime, timedelta
from time import monotonic
from zoneinfo import ZoneInfo

import httpx

from app.identity import USERS
from app.schemas import Appointment
from scripts.calendar_benchmark import database_metrics
from scripts.load_check import PEOPLE, credentials, key, latency, monitor, private_calendars
from scripts.recovery import admin_sql, require_disposable
from scripts.replica_check import endpoints

# Across the whole sweep each actor uses 544 API requests plus one fixture.
# Even the fastest run stays below the real rolling allowance of 600.
STAGES = ((4, 512), (16, 512), (32, 512), (64, 512), (128, 128))


async def measure(
    label: str, workers: int, count: int, send: Callable[[int], Awaitable[str]]
) -> Counter[str]:
    """Run a fixed number of requests with bounded concurrency, including failures."""
    jobs = iter(range(count))
    timings: dict[str, list[float]] = defaultdict(list)

    async def worker() -> None:
        for index in jobs:
            start = monotonic()
            try:
                outcome = await send(index)
            except httpx.TimeoutException:
                outcome = "timeout"
            except httpx.HTTPError:
                outcome = "transport"
            except (ValueError, TypeError, KeyError):
                outcome = "invalid_body"
            timings[outcome].append(1000 * (monotonic() - start))

    began = monotonic()
    async with asyncio.TaskGroup() as group:
        for _ in range(workers):
            group.create_task(worker())
    elapsed = monotonic() - began
    counts = Counter({name: len(values) for name, values in timings.items()})
    good = counts["book"] + counts["read"]
    print(
        f"{label} concurrency={workers} requests={count} elapsed={elapsed:.3f}s "
        f"successful={good / elapsed:.2f} req/s outcomes={dict(counts)}",
        flush=True,
    )
    for name, values in sorted(timings.items()):
        print(f"  {name}: {latency(values)}", flush=True)
    return counts


def failure(response: httpx.Response) -> str:
    if response.status_code == 429 and response.json()["error"]["code"] == "rate_limit":
        return "rate_limit"
    return f"unexpected_{response.status_code}"


async def calendar_request(
    client: httpx.AsyncClient,
    apis: tuple[str, str],
    people: list[dict[str, str]],
    fixtures: list[str],
    index: int,
) -> str:
    """Distribute independent writes and private lookups across both replicas."""
    block, actor = divmod(index, len(people))
    name = PEOPLE[actor]
    url = apis[(actor + block + block // 4) % 2] + "/appointments"
    headers = people[actor]
    booking = block % 4 == actor
    if booking:
        start = datetime(2400, 1, 1, tzinfo=UTC) + timedelta(hours=index)
        end = start + timedelta(minutes=30)
        title = f"Capacity {index}"
        args = dict(title=title, start_at=start.isoformat(), end_at=end.isoformat(), timezone="UTC")
        response = await client.post(url, headers=headers | key(), json=args)
    else:
        title = f"Private calendar {name}"
        response = await client.get(f"{url}/{fixtures[actor]}", headers=headers)
    if response.status_code != (201 if booking else 200):
        return failure(response)
    item = Appointment.model_validate_json(response.content)
    if (
        item.title != title
        or item.organizer_id != USERS[name]
        or len(item.members) != 1
        or item.status != "scheduled"
        or item.version != 1
        or (booking and (item.start_at != start or item.end_at != end))
        or (not booking and str(item.id) != fixtures[actor])
    ):
        return "incorrect"
    return "book" if booking else "read"


async def agent_burst(
    client: httpx.AsyncClient, agents: tuple[str, str], headers: dict[str, str]
) -> Counter[str]:
    """A fresh actor has 59 admissions left after creating the conversation."""
    async with asyncio.timeout(45):
        created = await client.post(agents[0] + "/conversations", headers=headers, json={})
        assert created.status_code == 201
        path = f"/conversations/{created.json()['id']}/messages"

        async def read(index: int) -> str:
            response = await client.get(agents[index % 2] + path, headers=headers)
            if response.status_code != 200:
                return failure(response)
            return "read" if response.json() == [] else "incorrect"

        return await measure("Agent burst", 80, 80, read)


def verify_storage(requests: int) -> None:
    """Only the four private calendars precede the measured scheduling requests."""
    bookings = len(PEOPLE) + requests // 4
    metrics = database_metrics()
    print("Database outcomes:", metrics)
    expected = {
        "committed": bookings,
        "reads": requests * 3 // 4,
        "replayed": 0,
        "conflicts": 0,
        "deadlocks": 0,
        "idle_transactions": 0,
    }
    assert expected.items() <= metrics.items(), metrics
    rows = admin_sql("""
        SELECT (SELECT count(*) FROM appointments),
               (SELECT count(*) FROM participant_slots),
               (SELECT count(*) FROM operations WHERE result IS NOT NULL),
               count(*), count(DISTINCT request_id)
        FROM audit_events
    """)
    total = requests + len(PEOPLE)
    assert list(map(int, rows.split("|"))) == [bookings, bookings, bookings, total, total], rows


def verify_admissions(requests: int) -> None:
    require_disposable()
    logs = subprocess.check_output(
        ["docker", "compose", "logs", "--no-color", "--no-log-prefix", "api", "agent"],
        text=True,
        timeout=20,
    )
    counts: Counter[str] = Counter()
    local: Counter[str] = Counter()
    for line in logs.splitlines():
        if not line.startswith("{"):
            continue
        event = json.loads(line)
        if event.get("event") == "http":
            counts[event["service"]] += 1
            if event["local_quota"]:
                local[event["service"]] += 1
    print(f"HTTP logs={dict(counts)} local quota fallback={sum(local.values())} {dict(local)}")
    assert counts == {"api": requests + len(PEOPLE), "agent": 81}, counts
    assert not local, local


async def main() -> None:
    require_disposable()
    apis, agents = endpoints("api"), endpoints("agent")
    people = credentials()
    limits = httpx.Limits(max_connections=128, max_keepalive_connections=128)
    offset = 0
    passed = True
    async with httpx.AsyncClient(limits=limits, timeout=12, trust_env=False) as client:
        fixtures = await private_calendars(client, apis[0], people, ZoneInfo("UTC"))

        async def send(index: int) -> str:
            return await calendar_request(client, apis, people, fixtures, offset + index)

        async with monitor(replicas=True) as usage, asyncio.timeout(180):
            for workers, count in STAGES:
                label = "REST burst" if count == workers else "REST"
                outcomes = await measure(label, workers, count, send)
                passed &= outcomes == {"book": count // 4, "read": 3 * count // 4}
                offset += count
            pressure = await agent_burst(client, agents, people[0])
    for service, samples in usage.items():
        print(f"{service}: {samples.summary()}")
    print(f"Expected 59 agent reads, 21 rate limits. Extra reads={max(pressure['read'] - 59, 0)}")
    verify_admissions(offset)
    verify_storage(offset)
    assert pressure == {"read": 59, "rate_limit": 21}, pressure
    assert passed, "Unexpected REST outcomes"


if __name__ == "__main__":
    asyncio.run(main())
