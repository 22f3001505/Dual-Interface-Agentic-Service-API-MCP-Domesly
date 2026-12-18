"""Exercise dependency failure and reconnection inside the disposable check project."""

import os
import subprocess
import time

import httpx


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


def main() -> None:
    if not os.getenv("COMPOSE_PROJECT_NAME", "").startswith("domesly-check-"):
        raise SystemExit("Use scripts/check.sh to isolate the outage test.")
    base = "http://127.0.0.1:" + os.environ["API_PORT"]
    agent = "http://127.0.0.1:" + os.environ["AGENT_PORT"]
    with httpx.Client(timeout=15, trust_env=False) as client:
        exercise_dependency(client, "mcp", agent)
        exercise_dependency(client, "postgres", base)
    print("MCP restart verified. Agent readiness returned 503 then 200.")
    total = subprocess.check_output(
        [
            "docker",
            "compose",
            "exec",
            "-T",
            "postgres",
            "psql",
            "-XAtq",
            "-U",
            "admin",
            "-d",
            "domesly",
            "-c",
            "SELECT count(*) FROM audit_events WHERE status='committed'",
        ],
        text=True,
    )
    assert int(total) > 0
    print(
        "PostgreSQL restart verified. REST readiness returned 503 then 200 and committed audit records persisted."
    )


if __name__ == "__main__":
    main()
