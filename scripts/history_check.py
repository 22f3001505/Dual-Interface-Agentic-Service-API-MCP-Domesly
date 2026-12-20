"""Measure indexed history, then verify a full page boundary in a disposable stack."""

import os
import subprocess
from datetime import UTC, datetime, timedelta
from time import monotonic
from uuid import UUID, uuid4

import httpx

from scripts.load_check import latency
from scripts.recovery import admin_sql, require_disposable

# Select only the one fixture in an otherwise empty benchmark project. Every
# synthetic read has the same appointment and version as the one real change.
READS = """
    INSERT INTO audit_events (
        id, request_id, correlation_id, actor_id, source, tool, appointment_id,
        version, status, duration_ms, changes
    )
    SELECT gen_random_uuid(), gen_random_uuid(), gen_random_uuid(), a.organizer_id,
           'api', 'get_appointment', a.id, a.version, 'read', 1, '{}'::jsonb
    FROM appointments a CROSS JOIN generate_series(1, 100000)
    WHERE a.title = 'History benchmark' AND (SELECT count(*) FROM appointments) = 1;
    ANALYZE audit_events;
    SELECT count(*) FROM audit_events WHERE status='read';
"""


def create_fixture(client: httpx.Client) -> UUID:
    require_disposable()
    assert admin_sql("SELECT count(*) FROM appointments;").strip() == "0"
    start = datetime.now(UTC) + timedelta(days=30)
    created = client.post(
        "appointments",
        headers={"Idempotency-Key": str(uuid4())},
        json={
            "title": "History benchmark",
            "start_at": start.isoformat(),
            "end_at": (start + timedelta(minutes=30)).isoformat(),
            "timezone": "UTC",
        },
    )
    assert created.status_code == 201, created.text
    assert admin_sql(READS).strip() == "100000"
    return UUID(created.json()["id"])


def measure(client: httpx.Client, appointment: UUID) -> list[float]:
    timings = []
    for index in range(35):
        start = monotonic()
        response = client.get(f"appointments/{appointment}/history")
        elapsed = 1000 * (monotonic() - start)
        assert response.status_code == 200, response.text
        events = response.json()["events"]
        assert len(events) == 1
        assert events[0]["tool"] == "book_appointment" and events[0]["version"] == 1
        if index >= 5:
            timings.append(elapsed)
    return timings


def verify_paging(client: httpx.Client, appointment: UUID) -> None:
    """Write real versions after timing so the single-change benchmark stays comparable."""
    require_disposable()
    path = f"appointments/{appointment}"
    base = datetime.now(UTC) + timedelta(days=31)
    for version in range(2, 103):
        start = base + timedelta(hours=version)
        changed = client.patch(
            f"{path}/reschedule",
            params={"expected_version": version - 1},
            headers={"Idempotency-Key": str(uuid4())},
            json={
                "start_at": start.isoformat(),
                "end_at": (start + timedelta(minutes=30)).isoformat(),
                "timezone": "UTC",
            },
        )
        assert changed.raise_for_status().json()["version"] == version
    first = client.get(f"{path}/history").raise_for_status().json()
    assert len(first["events"]) == 100 and first["next_before_version"] == 3
    older = (
        client.get(f"{path}/history", params={"before_version": first["next_before_version"]})
        .raise_for_status()
        .json()
    )
    assert older["next_before_version"] is None
    versions = [event["version"] for page in (first, older) for event in page["events"]]
    assert versions == list(range(102, 0, -1))
    print("History returned all 102 committed versions exactly once across two pages.")


def main() -> None:
    require_disposable()
    token = subprocess.check_output(
        ["docker", "compose", "run", "--rm", "-T", "--no-deps", "bootstrap", "token", "Alice"],
        text=True,
    ).strip()
    with httpx.Client(
        base_url=f"http://127.0.0.1:{os.environ['API_PORT']}/api/v1/",
        headers={"Authorization": f"Bearer {token}"},
        timeout=12,
        trust_env=False,
    ) as client:
        appointment = create_fixture(client)
        print("History with 100k prior reads:", latency(measure(client, appointment)))
        verify_paging(client, appointment)


if __name__ == "__main__":
    main()
