# Scheduling interfaces

The REST server exposes [Swagger UI](http://127.0.0.1:8000/docs) and [OpenAPI JSON](http://127.0.0.1:8000/openapi.json). The MCP server accepts [Streamable HTTP](https://modelcontextprotocol.io/specification/2025-11-25/basic/transports) at `http://127.0.0.1:8001/mcp`. It uses the [official Python SDK](https://github.com/modelcontextprotocol/python-sdk/tree/v1.x) with stateless JSON responses. Each request carries a bearer token. The caller's identity comes from the token. With Compose, `MCP_PORT` sets both the published port and the permitted loopback origins.

## Try both interfaces on one appointment

Run these commands from the project directory after starting Compose. The local operator can issue one-hour tokens for Alice, Rahul, Priya and Sam. Keep these tokens private. The example uses Python 3 on the host for UUIDs and dates, and the SDK already installed in the agent container.

```sh
TOKEN=$(docker compose run --rm --no-deps -T bootstrap token Alice)
export TOKEN
API=http://127.0.0.1:8000/api/v1
curl -fsS -H "Authorization: Bearer $TOKEN" "$API/users?query=Rahul"

KEY=$(python3 -c 'import uuid; print(uuid.uuid4())')
BODY=$(python3 - <<'PY'
import datetime as dt, json
start = (dt.datetime.now(dt.timezone.utc) + dt.timedelta(days=2)).replace(
    hour=9, minute=0, second=0, microsecond=0
)
print(json.dumps(dict(title="Design review", timezone="UTC",
                      start_at=start.isoformat(),
                      end_at=(start + dt.timedelta(minutes=30)).isoformat())))
PY
)
curl -fsS -X POST "$API/appointments" \
  -H "Authorization: Bearer $TOKEN" -H "Idempotency-Key: $KEY" \
  -H 'Content-Type: application/json' -d "$BODY"
curl -fsS -H "Authorization: Bearer $TOKEN" "$API/operations/$KEY"
```

The example reserves 09:00–09:30 UTC two days from today. Repeat the POST with the same `KEY` and `BODY` to retrieve the original booking. The following independent client discovers the tools, resolves the committed booking, adds Rahul and cancels the appointment to release the slot.

```sh
export KEY
docker compose exec -T -e TOKEN -e KEY agent python - <<'PY'
import asyncio, os, uuid
import httpx
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client

async def main():
    headers = {"Authorization": "Bearer " + os.environ["TOKEN"]}
    async with (
        httpx.AsyncClient(headers=headers, trust_env=False) as http,
        streamable_http_client(os.environ["MCP_URL"], http_client=http) as (read, write, _),
        ClientSession(read, write) as session,
    ):
        await session.initialize()
        print([tool.name for tool in (await session.list_tools()).tools])

        async def invoke(name, **args):
            result = await session.call_tool(name, args)
            if result.isError or not result.structuredContent:
                raise RuntimeError(result.content)
            return result.structuredContent["data"]

        op = await invoke("get_operation_status", operation_id=os.environ["KEY"])
        meeting = op["result"]
        [guest] = (await invoke("find_users", query="Rahul"))["users"]
        updated = await invoke("add_meeting_member", appointment_id=meeting["id"],
                               user_id=guest["id"], expected_version=meeting["version"],
                               operation_id=str(uuid.uuid4()))
        print(updated["members"])
        final = await invoke("cancel_appointment", appointment_id=updated["id"],
                             expected_version=updated["version"], operation_id=str(uuid.uuid4()))
        print(final["status"])

asyncio.run(main())
PY
unset TOKEN KEY
```

## Start a conversation

With Compose running, ask about availability and retrieve the recorded steps. The agent exposes [Swagger UI](http://127.0.0.1:8002/docs) and [OpenAPI JSON](http://127.0.0.1:8002/openapi.json).

```sh
TOKEN=$(docker compose run --rm -T --no-deps bootstrap token Alice)
BASE=http://127.0.0.1:8002/api/v1/conversations
CID=$(curl -fsS "$BASE" -H "Authorization: Bearer $TOKEN" \
  -H 'Content-Type: application/json' -d '{"timezone":"Asia/Kolkata"}' \
  | python3 -c 'import sys,json; print(json.load(sys.stdin)["id"])')

curl -fsS "$BASE/$CID/messages" -H "Authorization: Bearer $TOKEN" \
  -H "Idempotency-Key: $(python3 -c 'import uuid; print(uuid.uuid4())')" \
  -H 'Content-Type: application/json' -d '{"message":"Is Rahul free tomorrow at 3 PM?"}'
curl -fsS -H "Authorization: Bearer $TOKEN" "$BASE/$CID/runs"
unset TOKEN
```

| Relative to `/api/v1/conversations` | Contract |
|---|---|
| `POST` | Optional `timezone`. Returns `id`, `timezone` and `expires_at`. |
| `POST /{id}/messages` | Send `{"message":"…"}` and a UUID `Idempotency-Key`. Returns `turn_id`, `reply`, `status` and nullable `proposal_id`. |
| `GET /{id}/messages` | History for the caller. `limit` and `offset` count whole turns. |
| `GET /{id}/runs` | Sanitized chronological events within a page. `limit` and `offset` count steps. |

**Confirming a change** requires the `proposal_id` returned with that specific preview. For example, send `{"message":"yes","proposal_id":"f4929166-aa0b-47c0-b427-770b5e3219b1"}` with the real preview ID and a fresh message key. Send `"no"` with the same field to decline. Each preview lasts five minutes. Stale or missing IDs on a pending decision return HTTP 409. A client should attach the ID of the preview the user saw, even if another tab shows a newer one.

Use a fresh key for each new message or scheduling mutation. Retry a particular request with its original key and body. A `completed` turn can contain a clarification or rejection. For `unknown` outcomes, check the operation ID in the reply before requesting another change.

## Operation reference

All REST paths below use the `/api/v1` prefix. Each MCP call takes one flat JSON object with the same path, query and body fields combined. Path placeholders are UUIDs. A time window consists of `start_at`, `end_at` and `timezone`.

| REST | MCP | Additional inputs and effect |
|---|---|---|
| `GET /workspace` | `get_workspace` | No arguments. Returns the authenticated profile in `me` and up to 25 directory entries in `users`, including the caller. The agent keeps this directory out of planner context. |
| `GET /users` | `find_users` | Supply `query` to search names. Returns up to 25 users. |
| `POST /availability/check` | `check_availability` | Send a window and optional `member_ids`. Returns a single `available` flag for the group including the caller. |
| `POST /appointments` | `book_appointment` | Send a window, `title` and optional `member_ids`. The caller becomes organizer. |
| `GET /appointments` | `list_appointments` | Optional `start_at`, `end_at`, `status`, `limit`, `offset` and `cursor`. Returns `appointments` and `next_cursor`. |
| `GET /appointments/{appointment_id}` | `get_appointment` | Returns the current appointment, member roles and version. |
| `PATCH /appointments/{appointment_id}/reschedule` | `reschedule_appointment` | Supply a replacement window. An unchanged instant range and timezone returns 409 without a version increment or history entry. |
| `POST /appointments/{appointment_id}/cancel` | `cancel_appointment` | No body. Cancels the appointment and releases every slot. |
| `GET /appointments/{appointment_id}/members` | `list_meeting_members` | Includes the organizer. |
| `POST /appointments/{appointment_id}/members` | `add_meeting_member` | Supply `user_id` and optional `role`, which defaults to `required`. |
| `PATCH /appointments/{appointment_id}/members/{user_id}` | `update_meeting_member` | Supply `role` as `required` or `optional`. Both reserve time. |
| `DELETE /appointments/{appointment_id}/members/{user_id}` | `remove_meeting_member` | No body. Releases that guest's slot. |
| `GET /appointments/{appointment_id}/history` | `appointment_history` | Committed changes, newest first. Optional `limit` and exclusive `before_version`. |
| `GET /operations/{operation_id}` | `get_operation_status` | Returns the caller's original committed result and tool name. |

### Mutations and read access

- Use a fresh UUID for each write, supplied as the REST `Idempotency-Key` header or MCP `operation_id`. Use that same key to reconcile a lost response. A missing operation means there is no committed record visible yet. A concurrent request can still be in progress.
- To change an existing appointment, pass the current `expected_version` as a REST query parameter or MCP argument. This is optional and protects against stale edits. On `version_conflict`, read the latest appointment and confirm the intended change.
- Unknown query fields return 422, including on history and member reads. Send one value per REST query field, trace header and idempotency header. Use unique JSON keys at every level. Existing appointment changes accept only `expected_version` in the query, expressed as decimal digits from 1 to 2,147,483,647. Cancellation and member removal accept an empty request or `{}`. Putting the version in the body returns 422.
- Members can read their meetings. Only the organizer may change upcoming scheduled meetings. Cancellation is terminal. Guests removed from a meeting lose read access.
- Choose a future time, an IANA timezone and ISO timestamps including UTC or a valid offset for the zone. Both the submitted and localized timestamps must fall in years 2–9998. Duration must be 5 minutes to 8 hours of elapsed time. New booking and move history records use the same localized timestamps as the verified calendar snapshot. Adjacent slots are allowed. Up to 20 distinct guests may be invited. Exclude the organizer from the guest list.
- Calendar filters select appointments overlapping the supplied interval. Results are ordered by start time, then ID. Status accepts `scheduled` or `cancelled`. Page size defaults to 25 with a maximum of 100. Offset ranges from 0 to 10,000. URL-encode positive UTC offsets in query strings.

### Page through appointment history

The calendar loads up to 100 changes when you open **Meeting history**. Choose **Load older changes** for the next page. If the request fails, earlier results stay visible and you can retry the same page.

Request `GET /api/v1/appointments/{appointment_id}/history?limit=25`. The page size is 1–100, default 100. The response contains `events` and `next_before_version`. For example, if the latter is 43, request `?limit=25&before_version=43` to fetch retained changes older than version 43. Stop when the value is null. MCP accepts the same fields as integers on `appointment_history`. Each page checks current visibility. Newer edits leave older page boundaries intact. Operator retention can remove earlier entries.

### Page through a calendar

Request `GET /api/v1/appointments?status=scheduled&limit=25`. If `next_cursor` is present and non-null, pass it back as `cursor` with the same filters, omitting `offset`. MCP uses the same fields on `list_appointments`. A nonzero offset with a cursor returns a validation error. Each page checks the current actor's visibility. The cursor stores the last start instant and ID. Concurrent edits can move an item between pages. Use the appointment ID to detect repeats during a long traversal.

### Responses and errors

REST returns the resource directly. Booking returns HTTP 201. All other successful operations return 200, including member removal, which returns the updated appointment. A failed operation returns a JSON object such as `{"error":{"code":"conflict","message":"Calendar conflict. Check availability again."}}`.

| HTTP status | Meaning |
|---|---|
| 401 | Missing, invalid or expired token |
| 403 | Caller is forbidden to make the requested change |
| 404 | Missing or inaccessible resource |
| 405 | Unsupported method. The `Allow` header lists the available methods. |
| 409 | Calendar overlap, stale version, invalid state or reused key with different arguments |
| 410 | `operation_expired` on replay or status lookup after operator redaction. The key remains reserved. Check the calendar before making another change. |
| 413 / 422 | Body larger than 64 KiB or invalid input |
| 429 | Per-actor rate limit reached across replicas of the same service |
| 503 | Dependency failure or unverified outcome. Reconcile the operation ID before retrying. |

MCP tool responses include both JSON text and `structuredContent`. A successful availability check might return `{"ok":true,"data":{"available":false},"error":null}`. Domain errors set `isError` and return `{"ok":false,"data":{},"error":{"code":"validation","message":"Invalid arguments. Check the tool schema."}}`. Authentication failures occur at the HTTP boundary before discovery or tool execution.

For tracing, send a UUID in `X-Correlation-ID` and record the returned `X-Request-ID`. Each process exposes unauthenticated `/health/live` and `/health/ready` probes. Readiness requires a loadable Ed25519 verification key. It also checks the schema revision, login state, transaction mode, required privileges and active row security for each pool. No canary write is made. Agent readiness also checks MCP and, in live mode, the configured model catalog. The agent caches positive catalog matches for up to one minute. Database and MCP probes run on each request. The checks share a three-second deadline.
