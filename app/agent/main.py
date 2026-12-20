"""Conversation API for the MCP-only scheduling agent."""

import asyncio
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
from app.agent.client import mcp_endpoint
from app.agent.providers import provider_ready
from app.agent.recovery import reconcile
from app.schemas import Schema, Timezone
from app.web import NoQuery, make_app, router


async def mcp_ready() -> bool:
    try:
        endpoint, transport = mcp_endpoint()
        target = urlsplit(endpoint)
        if target.scheme not in {"http", "https"} or not target.hostname or target.username:
            return False
        url = target._replace(path="/health/ready", query="", fragment="").geturl()
        async with (
            asyncio.timeout(2),
            httpx.AsyncClient(trust_env=False, transport=transport) as client,
        ):
            async with client.stream("GET", url) as response:
                return response.status_code == 200
    except (TimeoutError, httpx.HTTPError, ValueError):
        return False


async def agent_ready() -> bool:
    return all(await asyncio.gather(db.ready("agent"), mcp_ready(), provider_ready()))


app = make_app("agent", readiness=agent_ready, maintenance=memory.maintain_memory)
api = router()


class Start(Schema):
    timezone: Timezone = "Asia/Kolkata"


class Conversation(BaseModel):
    id: UUID
    timezone: str
    expires_at: datetime


class Prompt(Schema):
    proposal_id: UUID | None = Field(
        default=None, description="Required for yes or no. Copy from the preview you are answering."
    )
    message: str = Field(min_length=1, max_length=4000, pattern=r"^[^\x00]+$")


class Reply(BaseModel):
    turn_id: UUID
    proposal_id: UUID | None = None
    reply: str
    status: Literal["completed", "unknown"]


class Message(BaseModel):
    turn_id: UUID
    role: Literal["assistant", "user"]
    proposal_id: UUID | None = None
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
        "stale_proposal": (
            409,
            "A decision needs the current preview's proposal_id. Request a new preview if it expired.",
        ),
        "busy": (409, "A turn is already running. Retry later with the same key."),
        "lease_lost": (409, "The turn expired. Inspect its operations before retrying."),
        "idempotency_conflict": (409, "This key belongs to another message."),
        "not_found": (404, "Conversation not found or expired."),
    }[exc.code]
    return JSONResponse(
        {"error": {"code": exc.code, "message": message}},
        status_code=status,
        headers={"Retry-After": str(int(memory.RENEW_INTERVAL))} if exc.code == "busy" else None,
    )


@api.post("/conversations", status_code=201, response_model=Conversation)
async def start(request: Request, _query: NoQuery, body: Start = Start()) -> memory.Data:
    """Start a private conversation. Relative dates use its IANA timezone."""
    return await memory.create(request.state.actor_id, body.timezone)


@api.post("/conversations/{conversation_id}/messages", response_model=Reply)
async def respond(
    request: Request,
    conversation_id: UUID,
    body: Prompt,
    key: Annotated[UUID, Header(alias="Idempotency-Key")],
    _query: NoQuery,
) -> memory.Data:
    """Process one message. A completed turn may be a clarification or a rejected action."""
    ctx = request.state
    args = (
        ctx.actor_id,
        conversation_id,
        key,
        body.message,
        ctx.request_id,
        ctx.correlation_id,
        body.proposal_id,
    )
    lease = await memory.reserve(*args)
    if isinstance(lease, memory.Recovery):
        await reconcile(lease, ctx.token, ctx.correlation_id)
        lease = await memory.reserve(*args)
        if isinstance(lease, memory.Recovery):
            raise memory.ConversationError("busy")
    if isinstance(lease, dict):
        return lease
    then = time.monotonic()
    try:
        async with lease.keep_alive(60):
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
                record_commit=lease.record,
                stage=lease.stage,
            )
    except memory.ConversationError:
        # A fenced worker cannot close or modify the recovered turn.
        raise
    except (Exception, asyncio.CancelledError) as exc:
        duration_ms = round(1000 * (time.monotonic() - then))
        if lease.write_possible or isinstance(exc, runtime.UnknownOutcome):
            # A failed finish leaves a recoverable lease and private intent.
            result = await lease.finish(
                memory.unknown_reply(lease.id),
                {},
                "unknown",
                duration_ms=duration_ms,
                error=type(exc).__name__,
            )
        else:
            result = await lease.interrupted_before_write(
                error="planning_timeout" if isinstance(exc, TimeoutError) else type(exc).__name__,
                duration_ms=duration_ms,
            )
        if isinstance(exc, asyncio.CancelledError):
            raise
        return result
    return await lease.finish(reply, state, duration_ms=round(1000 * (time.monotonic() - then)))


class Page(Schema):
    limit: int = Field(default=20, ge=1, le=100)
    offset: int = Field(default=0, ge=0, le=10_000)


class RunPage(Page):
    limit: int = Field(default=100, ge=1, le=100)


@api.get("/conversations/{conversation_id}/messages", response_model=list[Message])
async def messages(
    request: Request, conversation_id: UUID, page: Annotated[Page, Query()]
) -> list[memory.Data]:
    """Most recent page, in chronological order. Limit and offset count whole turns."""
    return await memory.inspect(
        request.state.actor_id, conversation_id, page.limit, page.offset, runs=False
    )


@api.get("/conversations/{conversation_id}/runs", response_model=list[Step])
async def runs(
    request: Request, conversation_id: UUID, page: Annotated[RunPage, Query()]
) -> list[memory.Data]:
    """Inspect sanitized steps in chronological order within a page, newest page first."""
    return await memory.inspect(
        request.state.actor_id, conversation_id, page.limit, page.offset, runs=True
    )


app.include_router(api)
