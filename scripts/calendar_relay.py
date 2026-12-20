"""Operate a single-host webhook relay. Operator commands access the private spool locally."""

import argparse
import asyncio
import logging
import os
import sqlite3
import time
from pathlib import Path
from uuid import UUID, uuid4

import httpx
import uvicorn
from fastapi import FastAPI

from app.integrations.client import PartnerClient
from app.integrations.queue import MAX_EVENTS, DeliveryQueue
from app.integrations.webhook import PATH, CalendarEvent, create_webhook, signature

PORT = 8010


def required(name: str) -> str:
    value = os.getenv(name, "").strip()
    if not value:
        raise SystemExit(f"Set {name} before starting the relay")
    return value


def partner_origin() -> str:
    url = httpx.URL(required("PARTNER_URL"))
    local = url.host in {"localhost", "127.0.0.1", "::1"}
    if (
        not url.host
        or url.userinfo
        or url.raw_path != b"/"
        or url.fragment
        or not (url.scheme == "https" or (local and url.scheme == "http"))
    ):
        raise SystemExit("Use a bare HTTPS partner origin or loopback HTTP")
    return str(url)


async def process(queue: DeliveryQueue, client: PartnerClient) -> None:
    while True:
        try:
            if not await queue.run_one(client):
                await asyncio.sleep(0.5)
        except sqlite3.Error:
            logging.error("Calendar spool unavailable. Check disk space and permissions.")
            await asyncio.sleep(2)


def service(queue: DeliveryQueue) -> FastAPI:
    origin = partner_origin()
    client_id = required("PARTNER_CLIENT_ID")
    secret = required("PARTNER_CLIENT_SECRET")
    refresh = required("PARTNER_REFRESH_TOKEN")

    async def worker() -> None:
        async with httpx.AsyncClient(base_url=origin, trust_env=False, timeout=5) as http:
            client = PartnerClient(
                http, client_id=client_id, client_secret=secret, refresh_token=refresh
            )
            await process(queue, client)

    return create_webhook(queue, required("WEBHOOK_SECRET").encode(), worker=worker)


def emit() -> None:
    event = CalendarEvent(
        event_id=uuid4(), appointment_id=uuid4(), version=1, tool="book_appointment"
    )
    raw = event.model_dump_json().encode()
    timestamp = str(int(time.time()))
    response = httpx.post(
        f"http://127.0.0.1:{PORT}{PATH}",
        content=raw,
        headers={
            "Content-Type": "application/json",
            "X-Calendar-Timestamp": timestamp,
            "X-Calendar-Signature": signature(required("WEBHOOK_SECRET").encode(), timestamp, raw),
        },
        trust_env=False,
    )
    response.raise_for_status()
    print(event.event_id)


def open_queue() -> DeliveryQueue:
    directory = Path(os.getenv("RELAY_DIRECTORY", ".domesly/relay"))
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    info = directory.stat()
    if directory.is_symlink() or info.st_uid != os.getuid() or info.st_mode & 0o077:
        raise SystemExit("Use a private relay directory owned by this account (mode 0700)")
    path = directory / "events.db"
    try:
        path.touch(mode=0o600, exist_ok=False)
    except FileExistsError:
        if path.is_symlink() or not path.is_file():
            raise SystemExit("Expected a regular database file") from None
        info = path.stat()
        if info.st_uid != os.getuid() or info.st_mode & 0o077:
            raise SystemExit(
                "Use a private database file owned by this account (mode 0600)"
            ) from None
    return DeliveryQueue(path)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    for name in ("serve", "emit", "dead", "status", "redrive"):
        command = commands.add_parser(name)
        if name == "dead":
            command.add_argument("--offset", type=int, default=0)
        if name in {"status", "redrive"}:
            command.add_argument("event_id", type=UUID)
    args = parser.parse_args()
    if args.command == "emit":
        emit()
        return
    queue = open_queue()
    if args.command == "serve":
        uvicorn.run(service(queue), host="127.0.0.1", port=PORT, limit_concurrency=64)
    elif args.command == "dead":
        if not 0 <= args.offset < MAX_EVENTS:
            parser.error("Offset outside queue capacity")
        for key, error in asyncio.run(queue.dead_letters(args.offset)):
            print(key, error)
    elif args.command == "status":
        print(asyncio.run(queue.status(args.event_id)) or "unknown")
    elif not asyncio.run(queue.redrive(args.event_id)):
        raise SystemExit("No dead letter for that event ID")
    else:
        print("queued")


if __name__ == "__main__":
    main()
