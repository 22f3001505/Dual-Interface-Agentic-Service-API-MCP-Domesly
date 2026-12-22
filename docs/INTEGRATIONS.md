# Calendar integration

[Run the public simulation](https://dual-interface-agentic-service-api-mcp-domesly.vercel.app/demo/integrations) without a token. A successful response has `verified: true` and `delivered_events: 1`. The demo creates a temporary SQLite queue and two in-process HTTP servers per request. It advances the queue clock instead of waiting for real backoff. No request data, real appointments, credentials or outbound network calls enter this scenario.

The optional relay accepts a signed appointment notification and forwards its four fields to a configured partner. The scheduler does not send bookings to a partner automatically. The [end-to-end evaluator](../scripts/evaluate.py) uses the cancellation from its synthetic appointment history to exercise the relay with the mock server.

## Run the integration tests

Use Python 3.13 and uv in the repository root. These tests run against isolated ASGI servers and temporary database files without a paid service or running Docker stack.

```sh
uv sync --locked
uv run --frozen pytest -q tests/test_calendar_integration.py tests/test_partner_client.py \
    tests/test_delivery_queue.py tests/test_mock_partner.py
```

| Scenario | Expected behavior |
|---|---|
| [Signed webhook](../app/integrations/webhook.py) | Invalid signatures and stale timestamps return 401. A valid event returns 202 after durable enqueue. An identical retry returns 200. A changed payload with the same ID returns 409. |
| [Partner authentication](../app/integrations/client.py) | The client exchanges a stable refresh grant for a bearer token. A 401 triggers one refresh and a replay with the same idempotency key. Another 401 sends the event to the dead-letter queue (DLQ). |
| [Partner throttling](../app/integrations/sandbox.py) | A 429 with `Retry-After: 2` delays that event for at least two seconds. Other due events can proceed. |
| [DLQ and recovery](../app/integrations/queue.py) | After three failed queue attempts the event stays on disk. An operator can requeue it after fixing the cause. The partner receives the original event ID on every attempt. |

## Run two local servers

After `uv sync --locked`, start the [mock partner](../scripts/mock_partner.py) in the first terminal. It issues synthetic tokens, serves the specified responses for authorized delivery requests and defaults to success once those responses are exhausted. Restart it to reset its in-memory state.

```sh
MOCK_PARTNER_OUTCOMES=401,429,503,503,200 uv run --frozen uvicorn \
    scripts.mock_partner:app --host 127.0.0.1 --port 8011
```

In a second terminal start the [relay](../scripts/calendar_relay.py) from the same checkout. Use these disposable credentials only with the local mock.

```sh
export WEBHOOK_SECRET="$(uv run --frozen python -c 'import secrets; print(secrets.token_hex(32))')"
export PARTNER_URL=http://127.0.0.1:8011
export PARTNER_CLIENT_ID=demo-client PARTNER_CLIENT_SECRET=demo-secret
export PARTNER_REFRESH_TOKEN=demo-refresh
uv run --frozen python -m scripts.calendar_relay serve &
RELAY_PID=$!
```

Wait for the relay to listen on `127.0.0.1:8010`. In that same terminal send one synthetic event and let the retries run.

```sh
EVENT=$(uv run --frozen python -m scripts.calendar_relay emit)
sleep 7
uv run --frozen python -m scripts.calendar_relay status "$EVENT"
uv run --frozen python -m scripts.calendar_relay dead
```

Wait until the status is `dead`. The mock logs should show one 401, one 429 and two 503 responses on the event endpoint. The 401 refresh happens within the first queue attempt. The next request will now succeed.

```sh
uv run --frozen python -m scripts.calendar_relay redrive "$EVENT"
sleep 2
uv run --frozen python -m scripts.calendar_relay status "$EVENT"
kill "$RELAY_PID"
unset WEBHOOK_SECRET PARTNER_URL PARTNER_CLIENT_ID PARTNER_CLIENT_SECRET PARTNER_REFRESH_TOKEN
```

Expect `delivered`. Stop the mock with Ctrl+C in the first terminal. The relay lists at most 100 dead letters at a time. Use `dead --offset 100` for the next page. Only a local operator with filesystem access can run `redrive`.

## Webhook contract and operations

Send `POST /webhooks/calendar` with `Content-Type: application/json`. The JSON object contains exactly `event_id` and `appointment_id` as UUIDs, a positive integer `version` and the scheduling mutation name in `tool`. Use the [event schema](../app/integrations/webhook.py) for the six supported names. Keep the raw body identical on retries.

- Set `X-Calendar-Timestamp` to the current Unix time in seconds. Set `X-Calendar-Signature` to `v1=` followed by the lowercase hexadecimal HMAC-SHA256 of the ASCII timestamp, a period and the original body bytes. The receiver accepts a five-minute window and caps the body at 4 KiB.
- The worker calls `POST /oauth/token` and `POST /v1/calendar/events` on one trusted origin. Outside loopback use HTTPS. Supply a non-rotating refresh grant and require partner deduplication by `Idempotency-Key`. The relay provides at-least-once delivery attempts. Partners should compare appointment versions if events arrive out of order.
- A timeout, transport failure, HTTP 408, 429 or 5xx uses delays of one then two seconds, extended by a longer valid `Retry-After`. If the final attempt has a valid retry delay, manual redrive preserves that deadline across restarts. The client has a ten-second deadline. A crashed worker’s lease expires after 60 seconds. Permanent rejection places an event in the DLQ immediately.
- Keep `RELAY_DIRECTORY` (default `.domesly/relay`) on a private persistent local filesystem with mode `0700`. The database uses mode `0600`. Success clears the payload and retains a digest for 24 hours. Expired receipts are removed on the next successful enqueue. Dead letters remain until redriven. Monitor the 10,000-record limit. At capacity the relay returns 503 for new IDs.
- The relay is a single-host process. For an external sender, terminate TLS at a trusted reverse proxy and limit request rates there. Keep provider secrets in a secret manager. The public Vercel deployment exposes only the fixed simulation for this integration.
