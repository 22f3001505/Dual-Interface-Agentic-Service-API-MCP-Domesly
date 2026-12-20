"""Verify the live agent against a real model and the running Compose services."""

import argparse
import re
import subprocess
from datetime import UTC, datetime, timedelta
from uuid import uuid4

from scripts.demo import API, BASE, call


def book_with_model(token: str, *, second_scenario: bool) -> None:
    if not __debug__:
        raise SystemExit("Run without optimization to verify real model responses.")
    start = (datetime.now(UTC) + timedelta(days=7, minutes=uuid4().int % 7200)).replace(
        second=0, microsecond=0
    )
    finish = start + timedelta(minutes=30)
    guest, title = ("Priya", "Roadmap Sync") if second_scenario else ("Rahul", "Model Smoke")
    conversations = BASE + "/api/v1/conversations"
    cid = call(token, conversations, {"timezone": "UTC"})["id"]
    path = f"{conversations}/{cid}"
    messages = path + "/messages"
    if second_scenario:
        prompt = (
            f'Please pencil in a half-hour call called "{title}" with {guest}. '
            f"Start at {start.isoformat()} and end at {finish.isoformat()}. "
            "Make sure both of us are free before proposing it."
        )
    else:
        prompt = (
            f"Book a meeting from {start.isoformat()} to {finish.isoformat()} in UTC. "
            f'Use exactly "{title}" as the title. Invite {guest} and check availability first.'
        )
    preview = call(token, messages, {"message": prompt})
    proposal = preview["reply"]
    print("Model proposal", proposal, flush=True)
    assert proposal.startswith("Book ") and guest in proposal and "Reply yes or no" in proposal
    runs = call(token, path + "/runs")
    read_tools = {row["event"]["tool"] for row in runs if row["event"]["status"] == "ok"}
    assert {"find_users", "check_availability"} <= read_tools, read_tools
    assert not any(row["event"]["status"] == "committed" for row in runs)

    reply = call(token, messages, {"message": "Yes.", "proposal_id": preview["proposal_id"]})[
        "reply"
    ]
    match = re.search(r"ID ([a-f0-9-]{36})", reply)
    assert reply.startswith("Meeting booked") and match, reply
    appointment = API + "/api/v1/appointments/" + match[1]
    cancelled = False
    try:
        snapshot = call(token, appointment)
        assert snapshot["status"] == "scheduled" and snapshot["title"] == title
        assert datetime.fromisoformat(snapshot["start_at"]) == start
        assert datetime.fromisoformat(snapshot["end_at"]) == finish
        assert {m["name"] for m in snapshot["members"]} == {"Alice", guest}
        attendance = call(token, messages, {"message": "Who is attending that meeting?"})["reply"]
        assert "Alice" in attendance and guest in attendance, attendance
        if second_scenario:
            preview = call(token, messages, {"message": "Cancel that meeting."})
            pending = preview["reply"]
            assert pending.startswith("Cancel ") and "Reply yes or no" in pending, pending
            assert call(token, appointment)["status"] == "scheduled"
            result = call(
                token, messages, {"message": "Yes.", "proposal_id": preview["proposal_id"]}
            )["reply"]
            cancelled = call(token, appointment)["status"] == "cancelled"
            assert result.startswith("Meeting cancelled") and cancelled, result
    finally:
        if not cancelled:
            cleanup = call(token, appointment + "/cancel", {})
            assert cleanup["status"] == "cancelled"
    print(f"Real model, MCP, confirmation, conversation context and REST verified for {title}.")


def main(*, extended: bool) -> None:
    token = subprocess.check_output(
        ["docker", "compose", "run", "--rm", "-T", "--no-deps", "bootstrap", "token", "Alice"],
        text=True,
    ).strip()
    book_with_model(token, second_scenario=False)
    if extended:
        book_with_model(token, second_scenario=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "--extended",
        action="store_true",
        help="Also verify a second phrasing and agent cancellation",
    )
    main(extended=parser.parse_args().extended)
