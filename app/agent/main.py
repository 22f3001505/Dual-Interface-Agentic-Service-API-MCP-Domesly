"""Conversation API for the MCP-only scheduling agent."""

import asyncio
import os
import time
from datetime import datetime
from typing import Annotated, Any, Literal
from urllib.parse import urlsplit
from uuid import UUID

import httpx
from fastapi import Header, Query, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from app import db
from app.agent import memory, runtime
from app.agent.providers import provider_ready
from app.schemas import Schema, Timezone
from app.web import make_app, router


async def mcp_ready() -> bool:
    try:
        target = urlsplit(os.getenv("MCP_URL", "http://localhost:8001/mcp"))
        if target.scheme not in {"http", "https"} or not target.hostname or target.username:
            return False
        url = target._replace(path="/health/ready", query="", fragment="").geturl()
        async with asyncio.timeout(2), httpx.AsyncClient(trust_env=False) as client:
            async with client.stream("GET", url) as response:
                return response.status_code == 200
    except (TimeoutError, httpx.HTTPError, ValueError):
        return False


async def agent_ready() -> bool:
    return all(await asyncio.gather(db.ready("agent"), mcp_ready(), provider_ready()))


app = make_app("agent", readiness=agent_ready)
api = router()


class Start(Schema):
    timezone: Timezone = "Asia/Kolkata"


class Conversation(BaseModel):
    id: UUID
    timezone: str
    expires_at: datetime


class Prompt(Schema):
    message: str = Field(min_length=1, max_length=4000, pattern=r"^[^\x00]+$")


class Reply(BaseModel):
    turn_id: UUID
    reply: str
    status: Literal["completed", "unknown"]


class Message(BaseModel):
    turn_id: UUID
    role: Literal["assistant", "user"]
    content: str
    created_at: datetime
    status: str


class Step(BaseModel):
    conversation_id: UUID
    actor_id: UUID
    request_id: UUID
    correlation_id: UUID
    turn_id: UUID
    step: int
    created_at: datetime
    event: dict[str, Any]


@app.exception_handler(memory.ConversationError)
async def failed(request: Request, exc: memory.ConversationError) -> JSONResponse:
    status, message = {
        "busy": (409, "A turn is already running. Retry later with the same key."),
        "lease_lost": (409, "The turn expired. Inspect its operations before retrying."),
        "idempotency_conflict": (409, "This key belongs to another message."),
        "not_found": (404, "Conversation not found or expired."),
    }[exc.code]
    return JSONResponse({"error": {"code": exc.code, "message": message}}, status_code=status)


@api.post("/conversations", status_code=201, response_model=Conversation)
async def start(request: Request, body: Start = Start()) -> memory.Data:
    """Start a private conversation. Relative dates use its IANA timezone."""
    return await memory.create(request.state.actor_id, body.timezone)


@api.post("/conversations/{conversation_id}/messages", response_model=Reply)
async def respond(
    request: Request,
    conversation_id: UUID,
    body: Prompt,
    key: Annotated[UUID, Header(alias="Idempotency-Key")],
) -> memory.Data:
    """Process one message. A completed turn may be a clarification or a rejected action."""
    ctx = request.state
    lease = await memory.reserve(
        ctx.actor_id, conversation_id, key, body.message, ctx.request_id, ctx.correlation_id
    )
    if isinstance(lease, dict):
        return lease
    then = time.monotonic()
    try:
        async with asyncio.timeout(60):
            reply, state = await runtime.run(
                message=body.message,
                history=lease.history,
                state=lease.state,
                timezone=lease.timezone,
                actor_id=ctx.actor_id,
                token=ctx.token,
                conversation_id=conversation_id,
                request_id=ctx.request_id,
                correlation_id=ctx.correlation_id,
                turn_id=lease.id,
                record=lease.record,
            )
            await lease.record(
                {
                    "tool": "agent",
                    "status": "completed",
                    "summary": "Reply prepared",
                    "duration_ms": round(1000 * (time.monotonic() - then)),
                }
            )
    except (Exception, asyncio.CancelledError) as exc:
        # The scheduler may already have committed. Avoid reporting a false failure
        # or blindly confirming a previously pending action a second time.
        lease.state.clear()
        await lease.record(
            {
                "tool": "agent",
                "status": "unknown",
                "summary": "Turn interrupted. Reconcile before retry.",
                "error": type(exc).__name__,
                "duration_ms": round(1000 * (time.monotonic() - then)),
            }
        )
        result = await lease.finish(memory.unknown_reply(lease.id), lease.state, "unknown")
        if isinstance(exc, asyncio.CancelledError):
            raise
        return result
    return await lease.finish(reply, state)


Limit = Annotated[int, Query(ge=1, le=100)]
Offset = Annotated[int, Query(ge=0, le=10_000)]


@api.get("/conversations/{conversation_id}/messages", response_model=list[Message])
async def messages(
    request: Request, conversation_id: UUID, limit: Limit = 20, offset: Offset = 0
) -> list[memory.Data]:
    """Most recent page, in chronological order. Limit and offset count whole turns."""
    return await memory.inspect(request.state.actor_id, conversation_id, limit, offset, runs=False)


@api.get("/conversations/{conversation_id}/runs", response_model=list[Step])
async def runs(
    request: Request, conversation_id: UUID, limit: Limit = 100, offset: Offset = 0
) -> list[memory.Data]:
    """Inspect sanitized steps in chronological order within a page, newest page first."""
    return await memory.inspect(request.state.actor_id, conversation_id, limit, offset, runs=True)


app.include_router(api)
