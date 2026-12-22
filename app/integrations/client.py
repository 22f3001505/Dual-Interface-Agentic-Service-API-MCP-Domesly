"""Deliver signed calendar events to one configured OAuth partner."""

import asyncio
import json
import math
import re
from dataclasses import dataclass, field
from email.utils import parsedate_to_datetime
from time import monotonic, time
from urllib.parse import quote_plus
from uuid import UUID

import httpx

from app.integrations import unique_fields

_MAX_GRANT_BYTES = 16_384
_MAX_DELAY = 2**31


class DeliveryError(Exception):
    """Only expose a stable error code and retry policy to the delivery queue."""

    def __init__(self, code: str, *, retryable: bool, retry_after: int = 0) -> None:
        super().__init__(code)
        self.code = code
        self.retryable = retryable
        self.retry_after = retry_after


def _retry_after(value: str) -> int:
    value = value.strip()
    if value.isascii() and value.isdecimal():
        digits = value.lstrip("0") or "0"
        return int(digits) if len(digits) <= 10 else _MAX_DELAY + 1
    try:
        date = parsedate_to_datetime(value)
        if date.tzinfo is not None:
            return max(0, math.ceil(date.timestamp() - time()))
    except (ValueError, OverflowError, OSError):
        pass
    return 0


def _check(response: httpx.Response, *, token: bool = False) -> None:
    if response.is_success:
        return
    status = response.status_code
    if status in {408, 429} or response.is_server_error:
        code = "rate_limited" if status == 429 else "upstream_unavailable"
        delay = _retry_after(response.headers.get("retry-after", ""))
        # Dead-letter an unschedulable delay instead of retrying earlier than requested.
        if delay > _MAX_DELAY:
            raise DeliveryError(code, retryable=False)
        raise DeliveryError(code, retryable=True, retry_after=delay)
    raise DeliveryError("token_rejected" if token else "rejected", retryable=False)


@dataclass(frozen=True)
class _Access:
    value: str = field(repr=False)
    expires: float


async def _parse_grant(response: httpx.Response, started: float) -> _Access:
    invalid = DeliveryError("invalid_token_response", retryable=False)
    if response.headers.get("content-encoding", "identity").lower() != "identity":
        raise invalid
    body = bytearray()
    async for chunk in response.aiter_bytes(chunk_size=4096):
        if len(body) + len(chunk) > _MAX_GRANT_BYTES:
            raise invalid
        body.extend(chunk)
    try:
        grant = json.loads(body.decode(), object_pairs_hook=unique_fields)
    except (ValueError, RecursionError):
        raise invalid from None
    if not isinstance(grant, dict) or str(grant.get("token_type")).lower() != "bearer":
        raise invalid
    token, ttl = grant.get("access_token"), grant.get("expires_in")
    if not isinstance(token, str) or not re.fullmatch(r"[a-zA-Z0-9._~+/-]{1,4096}={0,2}", token):
        raise invalid
    if type(ttl) is not int or not 0 < ttl <= _MAX_DELAY:
        raise invalid
    return _Access(token, started + ttl - min(30, ttl / 10))


class PartnerClient:
    """Reuse one access token per client. The sandbox uses a non-rotating refresh grant."""

    def __init__(
        self, http: httpx.AsyncClient, *, client_id: str, client_secret: str, refresh_token: str
    ) -> None:
        self._http = http
        self._auth = httpx.BasicAuth(quote_plus(client_id), quote_plus(client_secret))
        self._refresh_token = refresh_token
        self._lock = asyncio.Lock()
        self._access: _Access | None = None

    async def _get_access(self) -> _Access:
        async with self._lock:
            started = monotonic()
            if self._access and started < self._access.expires:
                return self._access
            async with self._http.stream(
                "POST",
                "/oauth/token",
                auth=self._auth,
                data={"grant_type": "refresh_token", "refresh_token": self._refresh_token},
                headers={"Accept-Encoding": "identity"},
                follow_redirects=False,
            ) as response:
                _check(response, token=True)
                self._access = await _parse_grant(response, started)
                return self._access

    async def deliver(self, event_id: UUID, payload: bytes) -> None:
        """Refresh once on 401. The queue owns all other retries and backoff."""
        try:
            async with asyncio.timeout(10):
                for _ in range(2):
                    access = await self._get_access()
                    async with self._http.stream(
                        "POST",
                        "/v1/calendar/events",
                        content=payload,
                        headers={
                            "Authorization": f"Bearer {access.value}",
                            "Idempotency-Key": str(event_id),
                            "Content-Type": "application/json",
                        },
                        auth=None,
                        follow_redirects=False,
                    ) as response:
                        if response.status_code != 401:
                            _check(response)
                            return
                        # A late 401 must not discard a newer grant from another task.
                        if self._access is access:
                            self._access = None
        except (TimeoutError, httpx.HTTPError):
            raise DeliveryError("upstream_unavailable", retryable=True) from None
        raise DeliveryError("unauthorized", retryable=False)
