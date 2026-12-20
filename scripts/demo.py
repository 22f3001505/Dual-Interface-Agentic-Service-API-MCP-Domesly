"""No local packages needed. Run python3 scripts/demo.py after Compose is healthy."""

import argparse
import json
import os
import re
import subprocess
import time
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen
from uuid import uuid4

BASE = "http://127.0.0.1:" + os.getenv("AGENT_PORT", "8002")
API = "http://127.0.0.1:" + os.getenv("API_PORT", "8000")


def call(token: str, path: str, body: dict[str, str] | None = None) -> Any:
    data = json.dumps(body).encode() if body is not None else None
    headers = {
        "Authorization": f"Bearer {token}",
        "Content-Type": "application/json",
        "Idempotency-Key": str(uuid4()),
    }
    try:
        with urlopen(Request(path, data=data, headers=headers), timeout=70) as response:
            return json.load(response)
    except HTTPError as exc:
        raise SystemExit(
            f"HTTP {exc.code} at {path}. Check the service and demo configuration."
        ) from None


def restart_agent() -> None:
    subprocess.run(["docker", "compose", "restart", "agent"], check=True)
    for _ in range(60):
        try:
            with urlopen(BASE + "/health/ready", timeout=2) as response:
                if response.status == 200:
                    return
        except (URLError, OSError):
            pass
        time.sleep(0.5)
    raise SystemExit("Agent failed to restart.")


def demo(restart: bool) -> None:
    print("Dual Interface Agentic Service (API & MCP, (Domesly))")
    token = subprocess.check_output(
        ["docker", "compose", "run", "--rm", "-T", "--no-deps", "bootstrap", "token", "Alice"],
        text=True,
    ).strip()
    directory = BASE + "/api/v1/conversations"
    cid = call(token, directory, {"timezone": "Asia/Kolkata"})["id"]
    url = f"{directory}/{cid}"
    print("Conversation", cid)
    prompts = [
        ("Book a meeting with Rahul tomorrow at 10 AM for 30 minutes.", "Meeting booked"),
        ("Add Priya.", "Member added"),
        ("Move it to 11 AM.", "Meeting rescheduled"),
        ("Who is attending?", "Attending"),
        ("Cancel it.", "Cancel the meeting"),
        ("Yes.", "Meeting cancelled"),
    ]
    proposal_id = None
    for i, (prompt, expected) in enumerate(prompts):
        if restart and i == 3:
            restart_agent()
        print("You →", prompt, flush=True)
        body = {"message": prompt}
        if proposal_id:
            body["proposal_id"] = proposal_id
        response = call(token, url + "/messages", body)
        proposal_id = response.get("proposal_id")
        reply = response["reply"]
        print("Agent →", reply)
        if not reply.startswith(expected):
            raise SystemExit("Unexpected response. Check demo mode and tomorrow's calendar.")
        if i == 0:
            match = re.search(r"ID ([a-f0-9-]{36})", reply)
            if not match:
                raise SystemExit("Booking lacks a verified ID.")
            appointment = API + "/api/v1/appointments/" + match[1]
    result = call(token, appointment)
    if result["status"] != "cancelled" or len(result["members"]) != 3:
        raise SystemExit("Verification failed.")
    print("REST verified", result["status"], "at version", result["version"])
    for step in call(token, url + "/runs"):
        event = step["event"]
        print(step["step"], event["tool"], event["status"], event["summary"])


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "--restart", action="store_true", help="Restart only the demo agent mid-conversation"
    )
    demo(parser.parse_args().restart)
