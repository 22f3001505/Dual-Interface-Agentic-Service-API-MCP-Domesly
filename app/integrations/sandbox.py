"""In-memory calendar partner for isolated demos and integration tests."""

from base64 import b64encode
from collections import deque
from time import monotonic
from urllib.parse import parse_qs
from uuid import UUID

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, Response

_BASIC = "Basic " + b64encode(b"demo-client:demo-secret").decode("ascii")


def create_partner(outcomes: tuple[int, ...] = ()) -> FastAPI:
    """Apply scripted responses to new authorized events, then accept by default."""
    if any(not 200 <= code <= 599 for code in outcomes):
        raise ValueError("Expected HTTP response codes from 200 to 599")

    partner = FastAPI(title="Calendar partner sandbox")
    partner.state.refreshes = 0
    partner.state.attempts = []
    partner.state.delivered = {}
    responses = deque(outcomes)
    bearer: str | None = None
    expires = 0.0

    @partner.post("/oauth/token")
    async def refresh(request: Request) -> JSONResponse:
        nonlocal bearer, expires
        if request.headers.getlist("authorization") != [_BASIC]:
            return JSONResponse({"error": "invalid_client"}, 401)
        try:
            form = parse_qs(
                (await request.body()).decode("ascii"),
                strict_parsing=True,
                keep_blank_values=True,
                max_num_fields=8,
            )
        except ValueError:
            return JSONResponse({"error": "invalid_request"}, 400)
        grant = form.get("grant_type")
        if grant != ["refresh_token"] or form.get("refresh_token") != ["demo-refresh"]:
            return JSONResponse({"error": "invalid_grant"}, 400)

        partner.state.refreshes += 1
        bearer = f"demo-access-{partner.state.refreshes}"
        expires = monotonic() + 3600
        return JSONResponse(
            {"access_token": bearer, "token_type": "Bearer", "expires_in": 3600},
            headers={"Cache-Control": "no-store"},
        )

    @partner.post("/v1/calendar/events")
    async def deliver(request: Request) -> Response:
        nonlocal bearer
        body = await request.body()
        if (
            not bearer
            or monotonic() >= expires
            or request.headers.getlist("authorization") != [f"Bearer {bearer}"]
        ):
            return JSONResponse({"error": "invalid_token"}, 401)
        try:
            (raw_key,) = request.headers.getlist("idempotency-key")
            key = str(UUID(raw_key))
        except ValueError:
            return JSONResponse({"error": "invalid_idempotency_key"}, 400)

        partner.state.attempts.append(key)
        if key in partner.state.delivered:
            if partner.state.delivered[key] != body:
                return JSONResponse({"error": "idempotency_conflict"}, 409)
            return JSONResponse({"accepted": True})

        code = responses.popleft() if responses else 200
        if code == 401:
            bearer = None
            return JSONResponse({"error": "invalid_token"}, 401)
        if code == 429:
            return JSONResponse({"error": "rate_limited"}, 429, headers={"Retry-After": "2"})
        if code >= 300:
            return Response(status_code=code)
        partner.state.delivered[key] = body
        if code in (204, 205):
            return Response(status_code=code)
        return JSONResponse({"accepted": True}, code)

    return partner
