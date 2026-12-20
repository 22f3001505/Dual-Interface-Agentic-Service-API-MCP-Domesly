"""Run mixed scheduling contention and agent reads in a disposable Compose project."""

import asyncio
import os
import re
import statistics
import subprocess
from collections.abc import AsyncIterator, Awaitable
from contextlib import asynccontextmanager, suppress
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from time import monotonic
from uuid import uuid4

import httpx

from app.identity import USERS

SERVICES = ("api", "mcp", "agent", "postgres")
MEMORY_UNITS = {"B": 1, "KiB": 1024, "MiB": 1024**2, "GiB": 1024**3, "TiB": 1024**4}


def credentials() -> list[dict[str, str]]:
    people = ("Alice", "Sam", "Priya", "Rahul")
    return [
        {
            "Authorization": "Bearer "
            + subprocess.check_output(
                ["docker", "compose", "run", "--rm", "-T", "--no-deps", "bootstrap", "token", name],
                text=True,
            ).strip(),
        }
        for name in people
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
    match = re.search(r"-(\w+)-\d+\s+(\d+(?:\.\d+)?)%\s+(\d+(?:\.\d+)?)([A-Za-z]+)\s+/", line)
    if not match:
        return
    service, cpu, memory, unit = match.groups()
    if service in usage and unit in MEMORY_UNITS and float(memory) > 0:
        usage[service].cpu.append(float(cpu))
        usage[service].memory.append(float(memory) * MEMORY_UNITS[unit] / 1024**2)


@asynccontextmanager
async def monitor() -> AsyncIterator[dict[str, Usage]]:
    """Stream only this project's containers through a single read-only Docker CLI."""
    usage = {service: Usage() for service in SERVICES}
    project = os.environ["COMPOSE_PROJECT_NAME"]
    try:
        process = await asyncio.create_subprocess_exec(
            "docker",
            "stats",
            "--format",
            "{{.Name}} {{.CPUPerc}} {{.MemUsage}}",
            *(f"{project}-{service}-1" for service in SERVICES),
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


async def main(seconds: int, lanes: int = 4) -> None:
    if not os.getenv("COMPOSE_PROJECT_NAME", "").startswith("domesly-check-"):
        raise SystemExit("Use DOMESLY_LOAD_SECONDS=60 scripts/check.sh to isolate test data.")
    if not __debug__:
        raise SystemExit("Run without Python optimization so correctness checks remain active.")
    if seconds < 2 or not 1 <= lanes <= 5:
        raise SystemExit("Use at least two seconds and 1–5 lanes.")
    api = f"http://127.0.0.1:{os.environ['API_PORT']}/api/v1"
    agent = f"http://127.0.0.1:{os.environ['AGENT_PORT']}/api/v1"
    people = credentials()
    scheduling: list[float] = []
    conversation: list[float] = []
    requests = Requests()
    start = datetime.now(UTC).replace(microsecond=0) + timedelta(days=365)
    async with httpx.AsyncClient(
        limits=httpx.Limits(max_connections=16), timeout=12, trust_env=False
    ) as client:

        async def race(offset: int) -> None:
            begins = start + timedelta(hours=offset)
            args = {
                "title": f"Contended slot {offset}",
                "start_at": begins.isoformat(),
                "end_at": (begins + timedelta(minutes=30)).isoformat(),
                "timezone": "UTC",
                "member_ids": [str(USERS["Priya"])],
            }
            operations = [person | key() for person in people[:2]]
            began = monotonic()
            responses = await asyncio.gather(
                *(
                    requests.measure(client.post(api + "/appointments", json=args, headers=headers))
                    for headers in operations
                )
            )
            assert sorted(r.status_code for r in responses) == [201, 409], [
                (r.status_code, r.text) for r in responses
            ]
            winner = 0 if responses[0].status_code == 201 else 1
            booked, conflict = responses[winner], responses[1 - winner]
            assert conflict.json()["error"]["code"] == "conflict", conflict.text
            path = api + "/appointments/" + booked.json()["id"]
            replay, lookup = await asyncio.gather(
                requests.measure(
                    client.post(api + "/appointments", json=args, headers=operations[winner])
                ),
                requests.measure(client.get(path, headers=people[winner])),
            )
            assert replay.status_code == 201 and replay.json() == booked.json(), replay.text
            assert lookup.status_code == 200 and lookup.json() == booked.json(), lookup.text
            cancelled = await requests.measure(
                client.post(path + "/cancel", headers=people[winner] | key())
            )
            assert cancelled.status_code == 200 and cancelled.json()["status"] == "cancelled"
            scheduling.append((monotonic() - began) * 1000)

        async def inspect_calendar(index: int) -> None:
            headers = people[index % len(people)]
            began = monotonic()
            created = await requests.measure(
                client.post(agent + "/conversations", headers=headers, json={"timezone": "UTC"})
            )
            assert created.status_code == 201, created.text
            path = agent + "/conversations/" + created.json()["id"]
            reply = await requests.measure(
                client.post(
                    path + "/messages",
                    headers=headers | key(),
                    json={"message": "List my appointments tomorrow."},
                    timeout=65,
                )
            )
            assert reply.status_code == 200 and reply.json()["status"] == "completed", reply.text
            assert reply.json()["reply"].startswith("No matching meetings"), reply.text
            conversation.append((monotonic() - began) * 1000)

        async with monitor() as usage:
            t0 = monotonic()
            for batch in range((seconds + 1) // 2):
                await asyncio.gather(
                    *(race(lanes * batch + lane) for lane in range(lanes)), inspect_calendar(batch)
                )
                deadline = t0 + min(seconds, 2 * (batch + 1))
                await asyncio.sleep(max(0, deadline - monotonic()))
                if (batch + 1) % 15 == 0:
                    print(
                        f"Load progress: {len(scheduling)} contested slots and "
                        f"{len(conversation)} agent workflows.",
                        flush=True,
                    )
            elapsed = monotonic() - t0

    assert len(requests.rest) == len(scheduling) * 5
    assert len(requests.agent) == len(conversation) * 2
    total = len(requests.rest) + len(requests.agent)
    print(
        f"Mixed load: {len(scheduling)} contested slots, {len(conversation)} agent workflows, "
        f"{total} public requests in {elapsed:.1f}s ({total / elapsed:.2f} req/s). "
        f"{lanes} lanes, peak {requests.peak} requests in flight. "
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


if __name__ == "__main__":
    asyncio.run(
        main(
            int(os.getenv("DOMESLY_LOAD_SECONDS", "60")), int(os.getenv("DOMESLY_LOAD_LANES", "4"))
        )
    )
