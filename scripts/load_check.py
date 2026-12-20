"""Run mixed scheduling contention and agent reads in a disposable Compose project."""

import argparse
import asyncio
import os
import re
import statistics
import subprocess
from collections import deque
from collections.abc import AsyncIterator, Awaitable
from contextlib import asynccontextmanager, suppress
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from time import monotonic
from uuid import uuid4
from zoneinfo import ZoneInfo

import httpx

from app.identity import USERS
from scripts import replica_check
from scripts.calendar_benchmark import (
    HISTORY,
    database_metrics,
    mcp_page_timings,
    page_timings,
    verify_metrics,
)
from scripts.recovery import admin_sql, require_disposable

PEOPLE = ("Alice", "Sam", "Priya", "Rahul")
SERVICES = ("api", "mcp", "agent", "postgres")
MEMORY_UNITS = {"B": 1, "KiB": 1024, "MiB": 1024**2, "GiB": 1024**3, "TiB": 1024**4}


def credentials() -> list[dict[str, str]]:
    return [
        {
            "Authorization": "Bearer "
            + subprocess.check_output(
                ["docker", "compose", "run", "--rm", "-T", "--no-deps", "bootstrap", "token", name],
                text=True,
            ).strip(),
        }
        for name in PEOPLE
    ]


def key() -> dict[str, str]:
    return {"Idempotency-Key": str(uuid4())}


def latency(values: list[float]) -> str:
    # Inclusive interpolation keeps the old p95 comparable, even on a short smoke run.
    percentiles = statistics.quantiles(values, n=100, method="inclusive")
    return (
        f"n={len(values)} p50={percentiles[49]:.1f} p95={percentiles[94]:.1f} "
        f"p99={percentiles[98]:.1f} max={max(values):.1f} ms"
    )


@dataclass
class Requests:
    """Record complete response times and peak client requests in flight."""

    rest: list[float] = field(default_factory=list)
    agent: list[float] = field(default_factory=list)
    active: int = 0
    peak: int = 0

    async def measure(self, call: Awaitable[httpx.Response]) -> httpx.Response:
        self.active += 1
        self.peak = max(self.peak, self.active)
        start = monotonic()
        try:
            result = await call
        finally:
            self.active -= 1
        values = self.agent if "/conversations" in result.request.url.path else self.rest
        values.append((monotonic() - start) * 1000)
        return result


@dataclass
class Usage:
    cpu: list[float] = field(default_factory=list)
    memory: list[float] = field(default_factory=list)

    def summary(self) -> str:
        if not self.cpu:
            return "unavailable (no valid Docker samples)"
        return (
            f"n={len(self.cpu)} CPU mean={statistics.fmean(self.cpu):.2f}% "
            f"max={max(self.cpu):.2f}% memory first={self.memory[0]:.1f} min={min(self.memory):.1f} "
            f"mean={statistics.fmean(self.memory):.1f} max={max(self.memory):.1f} "
            f"last={self.memory[-1]:.1f} MiB"
        )


def record_sample(line: str, usage: dict[str, Usage]) -> None:
    # Ignore terminal escape sequences and the CLI's initial 0B / 0B placeholders.
    match = re.search(r"-(\w+)-(\d+)\s+(\d+(?:\.\d+)?)%\s+(\d+(?:\.\d+)?)([A-Za-z]+)\s+/", line)
    if not match:
        return
    service, number, cpu, memory, unit = match.groups()
    if number != "1":
        service += f"-{number}"
    if service in usage and unit in MEMORY_UNITS and float(memory) > 0:
        usage[service].cpu.append(float(cpu))
        usage[service].memory.append(float(memory) * MEMORY_UNITS[unit] / 1024**2)


@asynccontextmanager
async def monitor(*, replicas: bool = False) -> AsyncIterator[dict[str, Usage]]:
    """Stream only this project's containers through a single read-only Docker CLI."""
    usage = {service: Usage() for service in SERVICES}
    if replicas:
        usage.update({f"{name}-2": Usage() for name in SERVICES if name != "postgres"})
    project = os.environ["COMPOSE_PROJECT_NAME"]
    names = [name if name.endswith("-2") else f"{name}-1" for name in usage]
    try:
        process = await asyncio.create_subprocess_exec(
            "docker",
            "stats",
            "--format",
            "{{.Name}} {{.CPUPerc}} {{.MemUsage}}",
            *(f"{project}-{name}" for name in names),
            stdout=asyncio.subprocess.PIPE,
        )
    except OSError:
        yield usage
        return

    async def consume() -> None:
        assert process.stdout is not None
        async for line in process.stdout:
            record_sample(line.decode(errors="replace"), usage)

    reader = asyncio.create_task(consume())
    try:
        yield usage
    finally:
        if process.returncode is None:
            with suppress(ProcessLookupError):
                process.kill()
        await process.wait()
        await reader


async def private_calendars(
    client: httpx.AsyncClient, api: str, people: list[dict[str, str]], zone: ZoneInfo
) -> list[str]:
    """Each actor has a different private appointment at the exact same time."""
    start = datetime.now(zone).replace(hour=13, minute=0, second=0, microsecond=0) + timedelta(
        days=1
    )
    ids = []
    for actor, headers in zip(PEOPLE, people, strict=True):
        response = await client.post(
            api + "/appointments",
            headers=headers | key(),
            json={
                "title": f"Private calendar {actor}",
                "timezone": zone.key,
                "start_at": start.isoformat(),
                "end_at": (start + timedelta(minutes=30)).isoformat(),
            },
        )
        assert response.status_code == 201, response.text
        ids.append(response.json()["id"])
    assert len(set(ids)) == len(PEOPLE)
    return ids


def verify_calendar(actor: str, appointment: str, listing: str, attendance: str) -> None:
    assert re.findall(r"\b[a-f0-9-]{36}\b", listing) == [appointment], listing
    assert f"Private calendar {actor} (scheduled)" in listing, listing
    assert attendance == f"Attending: {actor} (organizer).", attendance


def batch_budget(lanes: int) -> int:
    # Each actor makes three agent requests every other batch. In the worst
    # case a single organizer wins every race, with four REST calls per lane.
    # Reserve one REST request for the private calendar fixture.
    return min(40, 599 // (4 * lanes))


async def main(
    seconds: int, lanes: int = 4, interval_ms: int = 2000, *, replicas: bool = False
) -> None:
    require_disposable()
    if not 2 <= seconds <= 1800 or not 1 <= lanes <= 5 or not 0 <= interval_ms <= 2000:
        raise SystemExit("Use 2–1800 seconds, 1–5 lanes and an interval of 0–2000 ms.")
    if replicas:
        apis = replica_check.endpoints("api")
        agents = replica_check.endpoints("agent")
    else:
        api = f"http://127.0.0.1:{os.environ['API_PORT']}/api/v1"
        agent = f"http://127.0.0.1:{os.environ['AGENT_PORT']}/api/v1"
        apis, agents = (api, api), (agent, agent)
    people = credentials()
    scheduling: list[float] = []
    conversation: list[float] = []
    requests = Requests()
    # Keep synthetic races outside the calendar ranges used by integration tests.
    start = datetime(2400, 1, 1, tzinfo=UTC)
    admin_sql(HISTORY)
    async with httpx.AsyncClient(
        limits=httpx.Limits(max_connections=16), timeout=12, trust_env=False
    ) as client:
        if replicas:
            await replica_check.verify_mcp_replay(people[0])
        else:
            pages = await page_timings(client, apis[0], people[PEOPLE.index("Priya")])
            mcp = f"http://127.0.0.1:{os.environ['MCP_PORT']}/mcp"
            pages["MCP cursor"] = await mcp_page_timings(mcp, people[PEOPLE.index("Priya")])
            for name, timings in pages.items():
                print(f"10k calendar page ({name}):", latency(timings), flush=True)
        # Avoid crossing local midnight during a bounded run.
        zone = ZoneInfo("UTC" if datetime.now(UTC).hour < 22 else "Asia/Kolkata")
        appointments = await private_calendars(client, apis[0], people, zone)
        before = database_metrics()

        async def race(offset: int) -> None:
            # Alternate pairs in the fixed-rate test. Even a perpetual winner
            # uses at most 2 races x 4 requests x 60 bursts per minute.
            pair = 2 if replicas and offset % 2 else 0
            organizers = people[pair : pair + 2]
            begins = start + timedelta(hours=offset)
            args = {
                "title": f"Contended slot {offset}",
                "start_at": begins.isoformat(),
                "end_at": (begins + timedelta(minutes=30)).isoformat(),
                "timezone": "UTC",
                "member_ids": [str(USERS[PEOPLE[2 - pair]])],
            }
            operations = [person | key() for person in organizers]
            began = monotonic()
            responses = await asyncio.gather(
                *(
                    requests.measure(client.post(api + "/appointments", json=args, headers=headers))
                    for api, headers in zip(apis, operations, strict=True)
                )
            )
            assert sorted(r.status_code for r in responses) == [201, 409], [
                (r.status_code, r.text) for r in responses
            ]
            winner = 0 if responses[0].status_code == 201 else 1
            booked, conflict = responses[winner], responses[1 - winner]
            assert conflict.json()["error"]["code"] == "conflict", conflict.text
            # Replay the winning operation on the opposite replica.
            peer = apis[1 - winner]
            path = peer + "/appointments/" + booked.json()["id"]
            replay, lookup = await asyncio.gather(
                requests.measure(
                    client.post(peer + "/appointments", json=args, headers=operations[winner])
                ),
                requests.measure(client.get(path, headers=organizers[winner])),
            )
            assert replay.status_code == 201 and replay.json() == booked.json(), replay.text
            assert lookup.status_code == 200 and lookup.json() == booked.json(), lookup.text
            cancelled = await requests.measure(
                client.post(path + "/cancel", headers=organizers[winner] | key())
            )
            assert cancelled.status_code == 200 and cancelled.json()["status"] == "cancelled"
            scheduling.append((monotonic() - began) * 1000)

        async def inspect_calendar(index: int) -> None:
            actor = index % len(people)
            headers = people[actor]
            agent, peer = agents if index % 2 == 0 else agents[::-1]
            began = monotonic()
            created = await requests.measure(
                client.post(agent + "/conversations", headers=headers, json={"timezone": zone.key})
            )
            assert created.status_code == 201, created.text
            path = "/conversations/" + created.json()["id"] + "/messages"

            async def ask(target: str, message: str) -> str:
                reply = await requests.measure(
                    client.post(
                        target + path,
                        headers=headers | key(),
                        json={"message": message},
                        timeout=65,
                    )
                )
                assert reply.status_code == 200 and reply.json()["status"] == "completed", (
                    reply.text
                )
                return str(reply.json()["reply"])

            listing = await ask(peer, "List my appointments tomorrow.")
            roster = await ask(agent, "Who is attending?")
            verify_calendar(PEOPLE[actor], appointments[actor], listing, roster)
            conversation.append((monotonic() - began) * 1000)

        async def paced_batches() -> None:
            batch = 0
            report_at = t0 + 30
            completed: deque[float] = deque(maxlen=batch_budget(lanes))
            quota_wait = 0.0
            # Closed-loop batches bound outstanding work even for a slow live model.
            while monotonic() < t0 + seconds:
                if len(completed) == completed.maxlen:
                    # Count from completion so even a slow batch cannot cause a
                    # burst beyond the per-actor rolling minute allowance.
                    delay = min(t0 + seconds, completed[0] + 60) - monotonic()
                    if delay > 0:
                        quota_wait += delay
                        await asyncio.sleep(delay)
                        if monotonic() >= t0 + seconds:
                            break
                began = monotonic()
                await asyncio.gather(
                    *(race(lanes * batch + lane) for lane in range(lanes)),
                    inspect_calendar(2 * batch),
                    inspect_calendar(2 * batch + 1),
                )
                completed.append(monotonic())
                batch += 1
                deadline = min(t0 + seconds, began + interval_ms / 1000)
                await asyncio.sleep(max(0, deadline - monotonic()))
                if monotonic() >= report_at:
                    print(
                        f"Load progress: {len(scheduling)} contested slots and "
                        f"{len(conversation)} agent workflows.",
                        flush=True,
                    )
                    report_at = monotonic() + 30
            print(f"Wait for rolling quota: {quota_wait:.2f}s included in elapsed time.")

        async with monitor(replicas=replicas) as usage:
            t0 = monotonic()
            if replicas:
                await replica_check.fixed_arrivals(seconds, race, inspect_calendar)
                assert (len(scheduling), len(conversation)) == (seconds * 4, seconds)
            else:
                await paced_batches()
            elapsed = monotonic() - t0

    metrics = verify_metrics(before, database_metrics(), len(scheduling), len(conversation))
    print("Database outcomes:", metrics)
    assert len(requests.rest) == len(scheduling) * 5
    assert len(requests.agent) == len(conversation) * 3
    total = len(requests.rest) + len(requests.agent)
    mode = "2 replicas per adapter" if replicas else f"{lanes} race lanes and two agent lanes"
    print(
        f"Mixed load: {len(scheduling)} contested slots, {len(conversation)} agent workflows, "
        f"{total} public requests in {elapsed:.1f}s ({total / elapsed:.2f} req/s). "
        f"{mode}, peak {requests.peak} requests in flight. "
        f"Every race had one winner. Zero unexpected failures."
    )
    print("REST workflows:", latency(scheduling))
    print("Agent workflows:", latency(conversation))
    print("REST requests:", latency(requests.rest))
    print("Agent requests:", latency(requests.agent))
    print("Docker stats samples (100% CPU = one core, memory in MiB):")
    for service, samples in usage.items():
        print(f"{service}: {samples.summary()}")
    if all(samples.cpu for samples in usage.values()):
        combined = sum(statistics.fmean(samples.cpu) for samples in usage.values())
        print(f"Sum of service CPU means: {combined:.2f}%")
    if replicas:
        await replica_check.verify_agent_limit(agents, people[0])


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--replicas", action="store_true")
    asyncio.run(
        main(
            int(os.getenv("DOMESLY_LOAD_SECONDS", "60")),
            int(os.getenv("DOMESLY_LOAD_LANES", "4")),
            int(os.getenv("DOMESLY_LOAD_INTERVAL_MS", "2000")),
            replicas=parser.parse_args().replicas,
        )
    )
