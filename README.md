# Dual Interface Agentic Service (API & MCP, (Domesly))

The service schedules appointments through a REST API, a Model Context Protocol server and a conversational agent. REST and MCP expose the same 13 operations. The agent discovers tools over Streamable HTTP and checks their results before reporting a change.

## Live testing

[REST API docs](https://dual-interface-agentic-service-api-mcp-domesly.vercel.app/docs) · [MCP endpoint](https://dual-interface-agentic-service-api-mcp-domesly.vercel.app/mcp) · [Agent API docs](https://dual-interface-agentic-service-api-mcp-domesly.vercel.app/agent/docs) · [Service index](https://dual-interface-agentic-service-api-mcp-domesly.vercel.app/) · [GitHub Actions](https://github.com/22f3001505/Dual-Interface-Agentic-Service-API-MCP-Domesly/actions/workflows/ci.yml)

**[Run the calendar integration demo](https://dual-interface-agentic-service-api-mcp-domesly.vercel.app/demo/integrations)** without credentials. It simulates a signed webhook, token refresh, HTTP 429 and recovery from a dead-letter queue. Look for `"verified": true` and one delivered event. The [integration guide](docs/INTEGRATIONS.md) includes the test command and two-server setup.

The Vercel deployment uses Neon PostgreSQL and the demo planner. Documentation and health checks are public. Business calls and the Streamable HTTP MCP endpoint require a one-hour bearer token. An unauthenticated browser request to `/mcp` returns 401. See [hosted evaluation and token instructions](docs/HOSTED.md) for the exact commands. For immediate testing with a locally generated token, use the Docker workflow below.

## Start locally

Use Docker Compose v2.20.2 or newer and Python 3.10+ for the demo. If you already have a database, follow the [upgrade steps](#upgrade-an-existing-installation) to reuse your volumes and credentials.

```sh
git clone https://github.com/22f3001505/Dual-Interface-Agentic-Service-API-MCP-Domesly.git
cd Dual-Interface-Agentic-Service-API-MCP-Domesly
cp .env.example .env
docker compose up --build -d --wait
docker compose ps
python3 scripts/demo.py --restart
```

The [demo](docs/DEMO_GUIDE.md) books a meeting with Rahul, adds Priya, reschedules and restarts the agent. It checks that the conversation survived, then confirms cancellation. Expect `REST verified cancelled at version 4`. On a reused demo stack, keep tomorrow’s 10 AM and 11 AM slots free in Asia/Kolkata. Omit `--restart` to leave the agent running.

For a repeatable evaluation without restarting a service, use Python 3.13 and uv after the stack is healthy.

```sh
uv sync --locked
uv run --frozen python -m scripts.evaluate
```

The [evaluator](scripts/evaluate.py) discovers tools with the MCP SDK, checks an absent appointment, books a synthetic meeting, verifies idempotent replay and HTTP 409 over REST, then checks agent tool events, cancellation and database-backed history. Each successful run leaves one cancelled fixture and one conversation. The [failure suite](scripts/recovery.py) runs only in the disposable environment created by `scripts/check.sh`.

The default `demo` provider understands a [limited set of English requests](docs/AGENT.md). It needs no model credentials. Both modes use the actual MCP service and PostgreSQL. For broader language support, configure `LLM_PROVIDER=live`, `LLM_MODEL` and `LLM_API_KEY` in your local `.env` and run `docker compose up -d agent`. The live adapter uses an OpenAI-compatible Chat Completions endpoint and requests confirmation before each write. Live readiness also checks that the authenticated model catalog lists the configured model. The [Ollama guide](docs/AGENT.md#verify-with-ollama) covers a local model run.

To stop the stack, use `docker compose down`. Named volumes retain credentials, appointments and conversations. For startup issues, run `docker compose ps -a` and `docker compose logs --tail 50 migrate api mcp agent`. If you change ports in `.env`, export the same values before running the demo.

## Connect

| Process | Local address | Purpose |
|---|---|---|
| REST | [Swagger UI](http://127.0.0.1:8000/docs) · [OpenAPI](http://127.0.0.1:8000/openapi.json) | Calendar, availability, members, history and operation lookup |
| MCP | `http://127.0.0.1:8001/mcp` | Streamable HTTP for authenticated MCP clients |
| Agent | [Swagger UI](http://127.0.0.1:8002/docs) · [OpenAPI](http://127.0.0.1:8002/openapi.json) | Conversations, messages and recorded steps |
| PostgreSQL | Private Compose network | Scheduling, idempotency, history and conversation memory |

Each service provides `/health/live` and `/health/ready`. The one-shot `bootstrap` and `migrate` containers should exit with code 0. The other four services should be healthy.

### Start a conversation

The local operator can issue a one-hour bearer token for Alice, Rahul, Priya or Sam. Use the same token with all three interfaces. Keep it private. The signing key and database passwords are generated on first boot. They stay in Docker volumes.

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

The [REST and MCP examples](docs/INTERFACES.md) show how to book over REST and change the same appointment with an independent MCP client.

## Upgrade an existing installation

Keep your original `.env` and Compose project name. If you used the old default, set `COMPOSE_PROJECT_NAME=domesly` in `.env` before running Compose. Back up PostgreSQL and preserve the database, credential and audit volumes together.

Version 1.5.0 requires schema `0007`. Let active messages finish, then upgrade all three services together during a quiet window. Index builds can block writes.

```sh
docker compose stop agent api mcp
docker compose up --build -d --wait
docker compose ps -a
```

Check that `migrate` exited successfully and all four long-running services are healthy. Request a fresh preview for decisions created before revision `0003`. Before rolling back from `0007`, reconcile outstanding operations because the downgrade drops the private receipt column.

## Develop and verify

The application uses Python 3.13. The Docker build and CI use uv 0.13.16. For local development install [uv](https://docs.astral.sh/uv/) and run the following from the project root.

```sh
uv sync --locked
uv run --frozen pytest -q -m 'not integration'
uv run --frozen ruff check .
uv run --frozen ruff format --check .
uv run --frozen mypy app scripts
uv run --frozen pip-audit --local --progress-spinner off
scripts/check.sh
```

`scripts/check.sh` creates a disposable Compose project, runs the tests, checks restart and outage recovery, enforces 95% application statement coverage and removes the test stack. Override the default loopback ports 18000–18002 with `TEST_API_PORT`, `TEST_MCP_PORT` and `TEST_AGENT_PORT`. See the [test report](docs/TEST_REPORT.md) for results and benchmark commands.

## Scope

The local and hosted services each use four synthetic accounts. Optional attendees reserve calendar time too. Only organizers can edit an upcoming appointment. Members can view their appointments. Meetings last between five minutes and eight hours. Cancellation is terminal. The service has no external calendar sync, recurring events, mail delivery, public sign-up or separate frontend. Live mode sends scheduling context to the configured provider. Use synthetic data.

## Documentation

- [Agent behavior and live models](docs/AGENT.md) · [REST and MCP reference](docs/INTERFACES.md) · [Hosted access](docs/HOSTED.md)
- [Architecture and diagrams](docs/ARCHITECTURE.md) · [Design decisions](docs/DECISIONS.md) · [Security and retention](docs/SECURITY.md)
- [Requirements and tests](docs/REQUIREMENTS_MATRIX.md) · [Verification results](docs/TEST_REPORT.md) · [Submission checklist](PROJECT_STATUS.md)
