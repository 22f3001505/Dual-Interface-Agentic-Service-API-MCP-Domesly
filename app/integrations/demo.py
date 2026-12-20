"""Run the relay against isolated, in-process HTTP servers with a simulated queue clock."""

import asyncio
import secrets
import tempfile
import time
from pathlib import Path
from uuid import uuid4

import httpx

from app.integrations.client import PartnerClient
from app.integrations.queue import DeliveryQueue
from app.integrations.sandbox import create_partner
from app.integrations.webhook import PATH, CalendarEvent, create_webhook, signature


async def run_demo(event: CalendarEvent | None = None) -> dict[str, object]:
    event = event or CalendarEvent(
        event_id=uuid4(), appointment_id=uuid4(), tool="cancel_appointment", version=2
    )
    raw = event.model_dump_json().encode()
    key = secrets.token_bytes(32)
    timestamp = str(int(time.time()))
    headers = {
        "Content-Type": "application/json",
        "X-Calendar-Timestamp": timestamp,
        "X-Calendar-Signature": signature(key, timestamp, raw),
    }
    partner = create_partner((401, 429, 503, 503, 200))
    codes: list[int] = []

    async def record(response: httpx.Response) -> None:
        if response.request.url.path == "/v1/calendar/events":
            codes.append(response.status_code)

    now = time.time()
    with tempfile.TemporaryDirectory() as directory:
        path = Path(directory) / "events.db"
        queue = await asyncio.to_thread(DeliveryQueue, path, clock=lambda: now)
        webhook = create_webhook(queue, key)
        async with (
            httpx.AsyncClient(
                transport=httpx.ASGITransport(app=webhook),
                base_url="http://relay.test",
                headers=headers,
                trust_env=False,
            ) as ingress,
            httpx.AsyncClient(
                transport=httpx.ASGITransport(app=partner),
                base_url="http://partner.test",
                event_hooks={"response": [record]},
                trust_env=False,
            ) as upstream,
        ):
            client = PartnerClient(
                upstream,
                client_id="demo-client",
                client_secret="demo-secret",
                refresh_token="demo-refresh",
            )
            invalid = await ingress.post(PATH, content=raw + b" ")
            accepted = await ingress.post(PATH, content=raw)
            duplicate = await ingress.post(PATH, content=raw)
            await queue.run_one(client)
            now += 1
            early = await queue.run_one(client)
            now += 1
            await queue.run_one(client)
            now += 2
            await queue.run_one(client)
            # Reopen the spool to verify dead letters survive a worker restart.
            reopened = await asyncio.to_thread(DeliveryQueue, path, clock=lambda: now)
            before = await reopened.status(event.event_id)
            replay = await reopened.redrive(event.event_id)
            await reopened.run_one(client)
            after = await reopened.status(event.event_id)

    results = {
        "webhook": {
            "tampered": invalid.status_code,
            "accepted": accepted.status_code,
            "duplicate": duplicate.status_code,
        },
        "partner_http": codes,
        "token_grants": partner.state.refreshes,
        "retry_after_respected": not early,
        "before_redrive": before,
        "after_redrive": after,
        "delivered_events": len(partner.state.delivered),
    }
    verified = (
        results["webhook"] == {"tampered": 401, "accepted": 202, "duplicate": 200}
        and codes == [401, 429, 503, 503, 200]
        and partner.state.refreshes == 2
        and not early
        and before == "dead"
        and replay
        and after == "delivered"
        and partner.state.attempts == [str(event.event_id)] * 5
        and partner.state.delivered == {str(event.event_id): raw}
    )
    return {"mode": "simulated", "verified": verified, **results}
