"""A signed ingress for appointment notifications, independent of scheduling permissions."""

import asyncio
import hmac
import json
import re
import sqlite3
import time
from collections.abc import AsyncIterator, Callable, Coroutine
from contextlib import asynccontextmanager
from typing import Literal
from uuid import UUID

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field

from app import PROJECT_TITLE
from app.integrations import unique_fields
from app.integrations.queue import DeliveryQueue, EventConflict, QueueFull

PATH = "/webhooks/calendar"
MAX_BODY = 4096
MAX_AGE = 300


class CalendarEvent(BaseModel):
    """Only public identifiers and change metadata can leave the relay."""

    model_config = ConfigDict(extra="forbid")
    event_id: UUID
    appointment_id: UUID
    version: int = Field(strict=True, ge=1, le=2**31 - 1)
    tool: Literal[
        "book_appointment",
        "cancel_appointment",
        "reschedule_appointment",
        "add_meeting_member",
        "update_meeting_member",
        "remove_meeting_member",
    ]


def signature(secret: bytes, timestamp: str, raw: bytes) -> str:
    digest = hmac.digest(secret, timestamp.encode("ascii") + b"." + raw, "sha256")
    return "v1=" + digest.hex()


async def _read(request: Request, secret: bytes) -> tuple[CalendarEvent, bytes]:
    timestamps = request.headers.getlist("x-calendar-timestamp")
    signatures = request.headers.getlist("x-calendar-signature")
    if not (
        len(timestamps) == len(signatures) == 1
        and re.fullmatch(r"[0-9]{10}", timestamps[0])
        and re.fullmatch(r"v1=[a-f0-9]{64}", signatures[0])
        and abs(int(time.time()) - int(timestamps[0])) <= MAX_AGE
    ):
        raise HTTPException(401, "Invalid webhook signature")
    types = request.headers.getlist("content-type")
    if len(types) != 1 or types[0].split(";")[0].strip().lower() != "application/json":
        raise HTTPException(415, "Expected JSON")
    body = bytearray()
    async for chunk in request.stream():
        if len(body) + len(chunk) > MAX_BODY:
            raise HTTPException(413, "Event too large")
        body.extend(chunk)
    raw = bytes(body)
    if abs(int(time.time()) - int(timestamps[0])) > MAX_AGE or not hmac.compare_digest(
        signature(secret, timestamps[0], raw), signatures[0]
    ):
        raise HTTPException(401, "Invalid webhook signature")
    try:
        event = CalendarEvent.model_validate(
            json.loads(raw.decode(), object_pairs_hook=unique_fields)
        )
    except (ValueError, RecursionError) as exc:
        raise HTTPException(422, "Invalid calendar event") from exc
    return event, raw


def create_webhook(
    queue: DeliveryQueue,
    secret: bytes,
    *,
    worker: Callable[[], Coroutine[object, object, None]] | None = None,
) -> FastAPI:
    if len(secret) < 32:
        raise ValueError("A webhook signing key of at least 32 bytes is required")

    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[None]:
        async with asyncio.TaskGroup() as group:
            task = group.create_task(worker()) if worker else None
            try:
                yield
            finally:
                if task:
                    task.cancel()

    app = FastAPI(title=PROJECT_TITLE, summary="Calendar event relay", lifespan=lifespan)

    @app.post(PATH, status_code=202)
    async def accept(request: Request) -> JSONResponse:
        try:
            async with asyncio.timeout(5):
                event, raw = await _read(request, secret)
        except TimeoutError as exc:
            raise HTTPException(408, "Webhook read timed out") from exc
        try:
            inserted = await queue.enqueue(event.event_id, raw)
        except EventConflict as exc:
            raise HTTPException(409, "Event ID already used with a different body") from exc
        except (sqlite3.Error, QueueFull) as exc:
            raise HTTPException(503, "Queue unavailable", headers={"Retry-After": "30"}) from exc
        return JSONResponse(
            {"event_id": str(event.event_id), "duplicate": not inserted},
            status_code=202 if inserted else 200,
        )

    return app
