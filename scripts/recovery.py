"""Exercise dependency failure and reconnection inside the disposable check project."""

import os
import subprocess
import time
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

import httpx


def require_disposable() -> None:
    if not os.getenv("COMPOSE_PROJECT_NAME", "").startswith("domesly-check-"):
        raise SystemExit("Use scripts/check.sh to isolate test data and dependency failures.")
    if not __debug__:
        raise SystemExit("Run without Python optimization so correctness checks remain active.")


def admin_sql(command: str) -> str:
    require_disposable()
    return subprocess.check_output(
        [
            "docker",
            "compose",
            "exec",
            "-T",
            "postgres",
            "psql",
            "-XAtq",
            "-v",
            "ON_ERROR_STOP=1",
            "-U",
            "admin",
            "-d",
            "domesly",
            "-c",
            command,
        ],
        text=True,
        timeout=45,
    )


def exercise_dependency(
    client: httpx.Client,
    service: str,
    targets: list[str],
    verify: Callable[[bool], None],
) -> None:
    """Check the actual data path through an outage and after probes first turn green."""
    require_disposable()
    subprocess.run(["docker", "compose", "stop", service], check=True)
    try:
        for target in targets:
            assert client.get(target + "/health/live").status_code == 200
            assert client.get(target + "/health/ready").status_code == 503
        verify(False)
    finally:
        start = time.monotonic()
        subprocess.run(["docker", "compose", "start", service], check=True)

    while not all(client.get(target + "/health/ready").status_code == 200 for target in targets):
        if time.monotonic() - start >= 45:
            raise SystemExit(f"Readiness did not recover after restarting {service}.")
        time.sleep(0.5)
    ready = time.monotonic() - start
    for _ in range(10):
        verify(True)
        time.sleep(0.25)
    print(
        f"{service} restored readiness in {ready:.2f}s. "
        "10 consecutive REST replay, readback and MCP conversation checks passed."
    )


def verify_deferred_audit(client: httpx.Client, target: str, outcomes: dict[UUID, str]) -> None:
    """After replacing the API container, both health and durable audit must recover."""
    ids = ", ".join(f"'{key}'" for key in outcomes)
    query = (
        f"SELECT request_id, status FROM audit_events WHERE request_id IN ({ids}) "
        "AND changes = '{}'::jsonb"
    )
    deadline = time.monotonic() + 45
    while time.monotonic() < deadline:
        records = admin_sql(query).splitlines()
        if len(records) >= len(outcomes):
            assert sorted(records) == sorted(f"{key}|{value}" for key, value in outcomes.items())
            if client.get(target + "/health/ready").status_code == 200:
                print("Deferred read, rejection and failure audits survived API replacement.")
                return
        time.sleep(0.5)
    raise SystemExit("Writer readiness or deferred audit did not recover after API replacement.")


def exercise_reader(
    client: httpx.Client, target: str, headers: dict[str, str]
) -> Callable[[], str]:
    """Fail a write, then retry the same ledger key across all subsequent restarts."""
    operation = headers | {"Idempotency-Key": str(uuid4())}
    start = datetime.now(UTC) + timedelta(days=3)
    appointment = {
        "title": "Writer outage canary",
        "timezone": "UTC",
        "start_at": start.isoformat(),
        "end_at": (start + timedelta(minutes=30)).isoformat(),
    }
    url = target + "/api/v1/appointments"
    admin_sql("ALTER ROLE writer NOLOGIN")
    try:
        admin_sql(
            "SELECT pg_terminate_backend(pid) FROM pg_stat_activity "
            "WHERE datname = 'domesly' AND usename = 'writer'"
        )
        read = client.get(target + "/api/v1/users", headers=headers, params={"query": "Rahul"})
        assert read.status_code == 200, read.text
        assert any(person["name"] == "Rahul" for person in read.json()["users"])
        missing = client.get(f"{url}/{uuid4()}", headers=headers)
        assert missing.status_code == 404, missing.text
        write = client.post(url, headers=operation, json=appointment)
        assert write.status_code == 503, write.text
        outcomes = {
            UUID(read.headers["X-Request-ID"]): "read",
            UUID(missing.headers["X-Request-ID"]): "rejected",
            UUID(write.headers["X-Request-ID"]): "unknown",
        }
        assert len(outcomes) == 3
        # Replace the process and filesystem while the writer is still offline.
        subprocess.run(
            ["docker", "compose", "up", "-d", "--no-deps", "--force-recreate", "api"],
            check=True,
            timeout=120,
        )
    finally:
        admin_sql("ALTER ROLE writer LOGIN")
    verify_deferred_audit(client, target, outcomes)
    assert (
        int(admin_sql("SELECT count(*) FROM appointments WHERE title = 'Writer outage canary'"))
        == 0
    )
    print("Writer outage verified. The directory read returned 200 and the write failed with 503.")

    def replay() -> str:
        retry = client.post(url, headers=operation, json=appointment)
        assert retry.status_code == 201, retry.text
        return str(retry.json()["id"])

    return replay


def verify_backup() -> None:
    """Restore the synthetic database to a fresh database in this test cluster."""
    require_disposable()
    # Keep the backup inside the disposable container. Install the drop trap
    # only after createdb succeeds so an existing database can never be removed.
    run = """
set -eu
export PGUSER=admin
dump=$(mktemp)
trap 'rm -f "$dump"' EXIT
pg_dump -Fc -f "$dump" domesly
createdb -T template0 "$1"
trap 'rm -f "$dump"; dropdb "$1"' EXIT
pg_restore --exit-on-error --single-transaction -d "$1" "$dump"
psql -XAtq -v ON_ERROR_STOP=1 -d "$1"
"""
    query = """
SELECT a.status, a.version, count(DISTINCT e.id), count(DISTINCT o.operation_id),
       EXISTS (SELECT 1 FROM turns t JOIN tool_runs r ON t.id=r.turn_id
               WHERE t.message = 'Show meeting ' || a.id AND t.status='completed'),
       has_table_privilege('reader', 'appointments', 'SELECT'),
       has_table_privilege('reader', 'appointments', 'UPDATE')
FROM appointments a
JOIN audit_events e ON e.appointment_id=a.id AND e.status='committed'
JOIN operations o ON o.actor_id=e.actor_id AND o.operation_id=e.operation_id
WHERE a.title='Writer outage canary'
GROUP BY a.id
"""
    recovered = subprocess.check_output(
        [
            "docker",
            "compose",
            "exec",
            "-T",
            "postgres",
            "sh",
            "-c",
            run,
            "restore",
            "restore_" + uuid4().hex,
        ],
        input=query,
        text=True,
        timeout=90,
    )
    assert recovered.strip() == "cancelled|2|2|2|t|t|f", recovered
    print(
        "PostgreSQL restore verified booking, cancellation, receipts, tool steps and reader grants."
    )


def main() -> None:
    require_disposable()
    base = "http://127.0.0.1:" + os.environ["API_PORT"]
    agent = "http://127.0.0.1:" + os.environ["AGENT_PORT"]
    token = subprocess.check_output(
        ["docker", "compose", "run", "--rm", "-T", "--no-deps", "bootstrap", "token", "Alice"],
        text=True,
    ).strip()
    headers = {"Authorization": f"Bearer {token}"}
    with httpx.Client(timeout=15, trust_env=False) as client:
        replay = exercise_reader(client, base, headers)
        appointment = replay()
        path = base + "/api/v1/appointments/" + appointment
        chats = agent + "/api/v1/conversations"
        created = client.post(chats, headers=headers, json={"timezone": "UTC"})
        assert created.status_code == 201, created.text
        messages = chats + "/" + created.json()["id"] + "/messages"

        def verify(ready: bool, *, database: bool = False) -> None:
            read = client.get(path, headers=headers)
            if database and not ready:
                assert read.status_code == 503, read.text
                return
            assert read.status_code == 200 and read.json()["version"] == 1, read.text
            assert replay() == appointment
            response = client.post(
                messages,
                headers=headers | {"Idempotency-Key": str(uuid4())},
                json={"message": "Show meeting " + appointment},
                timeout=65,
            )
            assert response.status_code == 200, response.text
            reply = response.json()["reply"]
            if ready:
                assert "Writer outage canary (scheduled)" in reply and appointment in reply, reply
            else:
                assert "unavailable" in reply and appointment not in reply, reply

        verify(True)
        exercise_dependency(client, "mcp", [agent], verify)
        exercise_dependency(client, "postgres", [base, agent], lambda up: verify(up, database=True))
        cancelled = client.post(
            path + "/cancel", headers=headers | {"Idempotency-Key": str(uuid4())}
        )
        assert cancelled.status_code == 200 and cancelled.json()["version"] == 2, cancelled.text
    # The recovered write and cancellation must be the only committed versions.
    committed = admin_sql(
        "SELECT count(*) FROM audit_events e JOIN appointments a ON e.appointment_id = a.id "
        "WHERE e.status = 'committed' AND a.title = 'Writer outage canary'"
    )
    assert int(committed) == 2
    print("Writer retry and cancellation persisted exactly once through both outages.")
    verify_backup()


if __name__ == "__main__":
    main()
