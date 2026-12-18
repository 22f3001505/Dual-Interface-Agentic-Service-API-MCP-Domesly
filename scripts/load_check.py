"""Run paced concurrent scheduling workflows against a disposable Compose project."""

import asyncio
import os
import statistics
import subprocess
from datetime import UTC, datetime, timedelta
from time import monotonic
from uuid import uuid4

import httpx


async def main(seconds: int) -> None:
    if not os.getenv("COMPOSE_PROJECT_NAME", "").startswith("domesly-check-"):
        raise SystemExit("Use DOMESLY_LOAD_SECONDS=60 scripts/check.sh to isolate test data.")
    base_url = f"http://127.0.0.1:{os.environ['API_PORT']}/api/v1"
    token = subprocess.check_output(
        ["docker", "compose", "run", "--rm", "-T", "--no-deps", "bootstrap", "token", "Alice"],
        text=True,
    ).strip()
    timings: list[float] = []
    start = datetime.now(UTC).replace(microsecond=0) + timedelta(days=365)
    async with httpx.AsyncClient(
        base_url=base_url,
        headers={"Authorization": f"Bearer {token}"},
        limits=httpx.Limits(max_connections=8),
        timeout=8,
        trust_env=False,
    ) as client:

        async def workflow(offset: int) -> None:
            begins = start + timedelta(hours=offset)
            operation = {"Idempotency-Key": str(uuid4())}
            args = {
                "title": f"Load check {offset}",
                "start_at": begins.isoformat(),
                "end_at": (begins + timedelta(minutes=30)).isoformat(),
                "timezone": "UTC",
                "member_ids": [],
            }
            began = monotonic()
            booked = await client.post("/appointments", json=args, headers=operation)
            assert booked.status_code == 201, booked.text
            path = f"/appointments/{booked.json()['id']}"
            retry, lookup = await asyncio.gather(
                client.post("/appointments", json=args, headers=operation), client.get(path)
            )
            assert retry.status_code == 201 and retry.json() == booked.json(), retry.text
            assert lookup.status_code == 200 and lookup.json() == booked.json(), lookup.text
            cancelled = await client.post(
                path + "/cancel", headers={"Idempotency-Key": str(uuid4())}
            )
            assert cancelled.status_code == 200 and cancelled.json()["status"] == "cancelled"
            timings.append((monotonic() - began) * 1000)

        t0 = monotonic()
        for batch in range(seconds // 2):
            await asyncio.gather(*(workflow(4 * batch + lane) for lane in range(4)))
            await asyncio.sleep(max(0, t0 + 2 * (batch + 1) - monotonic()))
        elapsed = monotonic() - t0

    p95 = statistics.quantiles(timings, n=100, method="inclusive")[94]
    print(
        f"Sustained scheduling check: {len(timings)} workflows, {len(timings) * 4} requests, "
        f"{elapsed:.1f}s, zero assertion failures, p95 workflow latency {p95:.0f}ms."
    )


if __name__ == "__main__":
    duration = int(os.getenv("DOMESLY_LOAD_SECONDS", "60"))
    if duration < 2:
        raise SystemExit("Set DOMESLY_LOAD_SECONDS to at least two.")
    asyncio.run(main(duration))
