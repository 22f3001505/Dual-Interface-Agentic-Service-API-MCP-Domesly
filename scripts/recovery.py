"""Exercise dependency failure and reconnection inside the disposable check project."""

import os
import subprocess
import time
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import httpx


def admin_sql(command: str) -> str:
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
    )


def exercise_dependency(client: httpx.Client, service: str, target: str) -> None:
    subprocess.run(["docker", "compose", "stop", service], check=True)
    try:
        assert client.get(target + "/health/live").status_code == 200
        assert client.get(target + "/health/ready").status_code == 503
    finally:
        subprocess.run(["docker", "compose", "start", service], check=True)
    for _ in range(30):
        if client.get(target + "/health/ready").status_code == 200:
            return
        time.sleep(1)
    raise SystemExit(f"Readiness did not recover after restarting {service}.")


def exercise_reader(client: httpx.Client, target: str) -> None:
    token = subprocess.check_output(
        ["docker", "compose", "run", "--rm", "-T", "--no-deps", "bootstrap", "token", "Alice"],
        text=True,
    ).strip()
    headers = {"Authorization": f"Bearer {token}"}
    admin_sql("ALTER ROLE writer NOLOGIN")
    try:
        admin_sql(
            "SELECT pg_terminate_backend(pid) FROM pg_stat_activity "
            "WHERE datname = 'domesly' AND usename = 'writer'"
        )
        read = client.get(target + "/api/v1/users", headers=headers, params={"query": "Rahul"})
        assert read.status_code == 200, read.text
        assert any(person["name"] == "Rahul" for person in read.json()["users"])
        start = datetime.now(UTC) + timedelta(days=3)
        write = client.post(
            target + "/api/v1/appointments",
            headers=headers | {"Idempotency-Key": str(uuid4())},
            json={
                "title": "Writer outage canary",
                "timezone": "UTC",
                "start_at": start.isoformat(),
                "end_at": (start + timedelta(minutes=30)).isoformat(),
            },
        )
        assert write.status_code == 503, write.text
    finally:
        admin_sql("ALTER ROLE writer LOGIN")
    assert (
        int(admin_sql("SELECT count(*) FROM appointments WHERE title = 'Writer outage canary'"))
        == 0
    )
    print("Writer outage verified. The calendar read returned 200 and the write failed with 503.")


def main() -> None:
    if not os.getenv("COMPOSE_PROJECT_NAME", "").startswith("domesly-check-"):
        raise SystemExit("Use scripts/check.sh to isolate the outage test.")
    base = "http://127.0.0.1:" + os.environ["API_PORT"]
    agent = "http://127.0.0.1:" + os.environ["AGENT_PORT"]
    with httpx.Client(timeout=15, trust_env=False) as client:
        exercise_dependency(client, "mcp", agent)
        exercise_dependency(client, "postgres", base)
        exercise_reader(client, base)
    print("MCP restart verified. Agent readiness returned 503 then 200.")
    total = admin_sql("SELECT count(*) FROM audit_events WHERE status='committed'")
    assert int(total) > 0
    print(
        "PostgreSQL restart verified. REST readiness returned 503 then 200 and committed audit records persisted."
    )


if __name__ == "__main__":
    main()
