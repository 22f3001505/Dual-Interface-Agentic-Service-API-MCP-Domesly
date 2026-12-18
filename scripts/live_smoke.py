"""Verify the live agent against a real model and the running Compose services."""

import re
import subprocess
from datetime import UTC, datetime, timedelta
from uuid import uuid4

from scripts.demo import API, BASE, call


def main() -> None:
    token = subprocess.check_output(
        ["docker", "compose", "run", "--rm", "-T", "--no-deps", "bootstrap", "token", "Alice"],
        text=True,
    ).strip()
    start = (datetime.now(UTC) + timedelta(days=7, minutes=uuid4().int % 7200)).replace(
        second=0, microsecond=0
    )
    finish = start + timedelta(minutes=30)
    conversations = BASE + "/api/v1/conversations"
    cid = call(token, conversations, {"timezone": "UTC"})["id"]
    path = f"{conversations}/{cid}"
    messages = path + "/messages"
    prompt = (
        f"Book a meeting from {start.isoformat()} to {finish.isoformat()} in UTC. "
        'Use exactly "Model Smoke" as the title. Invite Rahul and check availability first.'
    )
    proposal = call(token, messages, {"message": prompt})["reply"]
    print("Model proposal", proposal, flush=True)
    assert proposal.startswith("Book ") and "Rahul" in proposal and "Reply yes or no" in proposal
    runs = call(token, path + "/runs")
    read_tools = {row["event"]["tool"] for row in runs if row["event"]["status"] == "ok"}
    assert {"find_users", "check_availability"} <= read_tools
    assert not any(row["event"]["status"] == "committed" for row in runs)

    reply = call(token, messages, {"message": "Yes."})["reply"]
    match = re.search(r"ID ([a-f0-9-]{36})", reply)
    assert reply.startswith("Meeting booked") and match, reply
    appointment = API + "/api/v1/appointments/" + match[1]
    try:
        snapshot = call(token, appointment)
        assert snapshot["status"] == "scheduled"
        assert snapshot["title"] == "Model Smoke"
        assert datetime.fromisoformat(snapshot["start_at"]) == start
        assert datetime.fromisoformat(snapshot["end_at"]) == finish
        assert {m["name"] for m in snapshot["members"]} == {"Alice", "Rahul"}
        attendance = call(token, messages, {"message": "Who is attending that meeting?"})["reply"]
        assert "Alice" in attendance and "Rahul" in attendance, attendance
    finally:
        assert call(token, appointment + "/cancel", {})["status"] == "cancelled"
    print("Real model, MCP, confirmation, conversation context and REST verified.")


if __name__ == "__main__":
    main()
