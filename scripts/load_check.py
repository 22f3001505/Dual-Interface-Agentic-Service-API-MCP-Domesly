"""Run mixed scheduling contention and agent reads in a disposable Compose project."""

import asyncio
import os
import statistics
import subprocess
from datetime import UTC, datetime, timedelta
from time import monotonic
from uuid import uuid4

import httpx

from app.identity import USERS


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


async def main(seconds: int) -> None:
    if not os.getenv("COMPOSE_PROJECT_NAME", "").startswith("domesly-check-"):
        raise SystemExit("Use DOMESLY_LOAD_SECONDS=60 scripts/check.sh to isolate test data.")
    api = f"http://127.0.0.1:{os.environ['API_PORT']}/api/v1"
    agent = f"http://127.0.0.1:{os.environ['AGENT_PORT']}/api/v1"
    people = credentials()
    scheduling: list[float] = []
    conversation: list[float] = []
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
                    client.post(api + "/appointments", json=args, headers=headers)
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
                client.post(api + "/appointments", json=args, headers=operations[winner]),
                client.get(path, headers=people[winner]),
            )
            assert replay.status_code == 201 and replay.json() == booked.json(), replay.text
            assert lookup.status_code == 200 and lookup.json() == booked.json(), lookup.text
            cancelled = await client.post(path + "/cancel", headers=people[winner] | key())
            assert cancelled.status_code == 200 and cancelled.json()["status"] == "cancelled"
            scheduling.append((monotonic() - began) * 1000)

        async def inspect_calendar(index: int) -> None:
            headers = people[index % len(people)]
            began = monotonic()
            created = await client.post(
                agent + "/conversations", headers=headers, json={"timezone": "UTC"}
            )
            assert created.status_code == 201, created.text
            path = agent + "/conversations/" + created.json()["id"]
            reply = await client.post(
                path + "/messages",
                headers=headers | key(),
                json={"message": "List my appointments tomorrow."},
                timeout=65,
            )
            assert reply.status_code == 200 and reply.json()["status"] == "completed", reply.text
            assert reply.json()["reply"].startswith("No matching meetings"), reply.text
            conversation.append((monotonic() - began) * 1000)

        t0 = monotonic()
        for batch in range(seconds // 2):
            await asyncio.gather(
                *(race(4 * batch + lane) for lane in range(4)), inspect_calendar(batch)
            )
            await asyncio.sleep(max(0, t0 + 2 * (batch + 1) - monotonic()))
            if (batch + 1) % 15 == 0:
                print(
                    f"Load progress: {len(scheduling)} contested slots and "
                    f"{len(conversation)} agent workflows.",
                    flush=True,
                )
        elapsed = monotonic() - t0

    p95_rest = statistics.quantiles(scheduling, n=100, method="inclusive")[94]
    p95_agent = (
        statistics.quantiles(conversation, n=100, method="inclusive")[94]
        if len(conversation) > 1
        else conversation[0]
    )
    requests = len(scheduling) * 5 + len(conversation) * 2
    print(
        f"Mixed load: {len(scheduling)} contested slots, {len(conversation)} agent workflows, "
        f"{requests} public requests in {elapsed:.1f}s. Every race had one winner. "
        f"Zero unexpected failures. p95 full workflow latency REST {p95_rest:.0f}ms "
        f"and agent {p95_agent:.0f}ms."
    )


if __name__ == "__main__":
    duration = int(os.getenv("DOMESLY_LOAD_SECONDS", "60"))
    if duration < 2:
        raise SystemExit("Set DOMESLY_LOAD_SECONDS to at least two.")
    asyncio.run(main(duration))
