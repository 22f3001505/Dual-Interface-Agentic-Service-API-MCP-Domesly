"""Stateless bearer authentication and request bounds shared by all three entry points."""

import asyncio
import json
import os
import time
from collections import deque
from functools import cache
from uuid import UUID, uuid4

import jwt
from cryptography.exceptions import UnsupportedAlgorithm
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
from cryptography.hazmat.primitives.serialization import load_pem_public_key
from starlette.applications import Starlette
from starlette.datastructures import Headers, MutableHeaders, QueryParams, State
from starlette.middleware.trustedhost import TrustedHostMiddleware
from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from app import quota
from app.db import pool_usage
from app.identity import AUDIENCE, GENERATIONS, ISSUER, MAX_TOKEN_SECONDS, SAMPLES, SECRETS
from app.json_fields import unique_fields

PUBLIC = {
    "/health/live",
    "/health/ready",
    "/docs",
    "/docs/oauth2-redirect",
    "/redoc",
    "/openapi.json",
}
BODY_LIMIT = 64 * 1024


class VerificationUnavailable(Exception):
    """The service cannot validate credentials with its current configuration."""


@cache
def verification_key() -> Ed25519PublicKey:
    configured = os.getenv("DOMESLY_VERIFY_PEM")
    try:
        key = load_pem_public_key(
            configured.encode("ascii")
            if configured
            else (SECRETS / "public/verification.pem").read_bytes()
        )
    except (OSError, ValueError, UnsupportedAlgorithm) as exc:
        raise VerificationUnavailable from exc
    if not isinstance(key, Ed25519PublicKey):
        raise VerificationUnavailable
    return key


def authenticate(headers: Headers) -> tuple[UUID, str]:
    scheme, _, token = headers.get("authorization", "").partition(" ")
    if (
        scheme.lower() != "bearer"
        or len(headers.getlist("authorization")) != 1
        or len(token) > 2048
    ):
        raise ValueError
    claims = jwt.decode(
        token,
        verification_key(),
        algorithms=["EdDSA"],
        audience=AUDIENCE,
        issuer=ISSUER,
        options={"require": ["exp", "iat", "sub", "aud", "iss"]},
    )
    actor = UUID(claims["sub"])
    # Pre-upgrade demo tokens have no generation. Managed tokens always require one.
    generation = claims.get("generation")
    if "generation" not in claims and any(actor == user.id for user in SAMPLES):
        generation = 1
    if (
        type(generation) is not int
        or GENERATIONS.get(actor) != generation
        or type(claims["iat"]) is not int
        or type(claims["exp"]) is not int
        or not 0 < claims["exp"] - claims["iat"] <= MAX_TOKEN_SECONDS
    ):
        raise ValueError
    return actor, token


class Boundary:
    def __init__(self, app: ASGIApp, service: str):
        self.app = app
        self.service = service
        self.requests: dict[UUID, deque[float]] = {}
        # Only authenticated directory IDs reach this map. Queue competing
        # updates to the same budget before they can occupy pool connections.
        self.admissions: dict[UUID, asyncio.Lock] = {}

    def throttled(self, actor: UUID, now: float) -> bool:
        recent = self.requests.setdefault(actor, deque())
        while recent and recent[0] <= now - 60:
            recent.popleft()
        if len(recent) >= quota.capacity(self.service):
            return True
        recent.append(now)
        return False

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http" or scope["path"] in PUBLIC:
            await self.app(scope, receive, send)
            return
        start = time.monotonic()
        state = State(scope.setdefault("state", {}))
        state.request_id = uuid4()
        state.correlation_id = state.request_id
        state.conversation_id = None
        headers = Headers(scope=scope)
        status = 0
        failure: str | None = None
        local_quota = False

        async def respond(message: Message) -> None:
            nonlocal status
            if message["type"] == "http.response.start":
                status = message["status"]
                outgoing = MutableHeaders(scope=message)
                outgoing["X-Request-ID"] = str(state.request_id)
                outgoing["X-Correlation-ID"] = str(state.correlation_id)
                outgoing["Cache-Control"] = "no-store"
            await send(message)

        async def reject(code: int, label: str, reason: str) -> None:
            error = {"error": {"code": label, "message": reason}}
            auth = {"WWW-Authenticate": "Bearer"} if code == 401 else {}
            await JSONResponse(error, status_code=code, headers=auth)(scope, receive, respond)

        try:
            try:
                state.actor_id, state.token = authenticate(headers)
            except VerificationUnavailable:
                return await reject(503, "unavailable", "Authentication temporarily unavailable.")
            except (jwt.InvalidTokenError, ValueError, TypeError):
                return await reject(401, "unauthorized", "A valid access token is required.")
            gate = self.admissions.setdefault(state.actor_id, asyncio.Lock())
            async with asyncio.timeout(2.5 + quota.admission_timeout()), gate:
                admitted = await quota.admit(self.service, state.actor_id)
            local_quota = admitted is None
            # Shadow admissions so losing the shared counter does not grant a
            # fresh local minute. Only PostgreSQL decides when it is reachable.
            at_limit = admitted is False or self.throttled(state.actor_id, time.monotonic())
            if admitted is False or (local_quota and at_limit):
                return await reject(429, "rate_limit", "Too many requests. Retry later.")
            # These contracts have no repeated fields. Never choose one of two
            # conflicting retry keys, version preconditions or trace identities.
            unique = ("idempotency-key", "x-correlation-id", "x-conversation-id")
            if any(len(headers.getlist(name)) > 1 for name in unique):
                return await reject(422, "validation", "Repeated request header.")
            if self.service != "mcp" and scope["query_string"]:
                query = QueryParams(scope["query_string"])
                if len(query.multi_items()) != len(query):
                    return await reject(422, "validation", "Repeated query parameter.")
            try:
                if "x-correlation-id" in headers:
                    state.correlation_id = UUID(headers["x-correlation-id"])
                if "x-conversation-id" in headers:
                    state.conversation_id = UUID(headers["x-conversation-id"])
            except ValueError:
                return await reject(422, "validation", "Trace identifiers must be UUIDs.")

            # Bound chunked requests as well as those carrying a Content-Length.
            body = bytearray()
            async with asyncio.timeout(10):
                while True:
                    part = await receive()
                    if part["type"] == "http.disconnect":
                        return
                    body.extend(part.get("body", b""))
                    if len(body) > BODY_LIMIT:
                        return await reject(413, "body_too_large", "Request exceeds 64 KiB.")
                    if not part.get("more_body", False):
                        break
            if body:
                try:
                    json.loads(body, object_pairs_hook=unique_fields)
                except json.JSONDecodeError:
                    # Let the API or MCP transport return its native parse error.
                    pass
                except (ValueError, RecursionError):
                    return await reject(422, "validation", "Ambiguous or invalid JSON fields.")
            buffered = True

            async def replay() -> Message:
                nonlocal buffered
                if buffered:
                    buffered = False
                    return {"type": "http.request", "body": bytes(body), "more_body": False}
                return await receive()

            await self.app(scope, replay, respond)
        except Exception as exc:
            failure = type(exc).__name__
            # No raw exception, URL, body, query, header or provider content in access logs.
            if status:
                raise
            await reject(
                503, "unavailable", "Request incomplete. Check the operation before retrying."
            )
        finally:
            print(
                json.dumps(
                    {
                        "event": "http",
                        "service": self.service,
                        "status": status,
                        "method": scope["method"],
                        "route": getattr(scope.get("route"), "path", None),
                        "db_checked_out": pool_usage(),
                        "failure": failure,
                        "local_quota": local_quota,
                        "actor_id": str(getattr(state, "actor_id", "")),
                        "request_id": str(state.request_id),
                        "correlation_id": str(state.correlation_id),
                        "timestamp": time.time(),
                        "duration_ms": round(1000 * (time.monotonic() - start)),
                    }
                )
            )


def install(app: Starlette, service: str) -> None:
    app.add_middleware(Boundary, service=service)
    app.add_middleware(
        TrustedHostMiddleware,
        allowed_hosts=["127.0.0.1", "localhost", "mcp", "api", "agent", "testserver"],
    )
