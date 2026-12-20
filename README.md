# Dual Interface Agentic Service (API & MCP, (Domesly))

The service schedules appointments through a REST API, a Model Context Protocol server and a conversational agent. REST and MCP expose the same 13 operations. The agent discovers tools over Streamable HTTP and checks their results before reporting a change.

## Live testing

[REST API docs](https://dual-interface-agentic-service-api-mcp-domesly.vercel.app/docs) · [MCP endpoint](https://dual-interface-agentic-service-api-mcp-domesly.vercel.app/mcp) · [Agent API docs](https://dual-interface-agentic-service-api-mcp-domesly.vercel.app/agent/docs) · [Service index](https://dual-interface-agentic-service-api-mcp-domesly.vercel.app/) · [GitHub Actions](https://github.com/22f3001505/Dual-Interface-Agentic-Service-API-MCP-Domesly/actions/workflows/ci.yml)

The Vercel deployment uses Neon PostgreSQL and the demo planner. Documentation and health checks are public. Business calls and the Streamable HTTP MCP endpoint require a one-hour bearer token. An unauthenticated browser request to `/mcp` returns 401. See [hosted evaluation and token instructions](docs/HOSTED.md) for the exact commands. For immediate testing with a locally generated token, use the Docker workflow below.

## Start locally

**Upgrading an existing installation?** Keep your existing `.env`. If you used the old Compose default, set `COMPOSE_PROJECT_NAME=domesly` in that file before starting the stack so Docker reuses your existing database, credentials and audit volumes. Fresh installations use the new project name automatically.

**Try the complete workflow.** You need Docker with Compose v2.20.2 or newer, a running Docker engine and Python 3.10+ for the optional host demo. The repository contains [docker-compose.yml](docker-compose.yml). Skip the clone and directory change if you are already in the checkout. The first build downloads pinned images and packages.

```sh
git clone https://github.com/22f3001505/Dual-Interface-Agentic-Service-API-MCP-Domesly.git
cd Dual-Interface-Agentic-Service-API-MCP-Domesly
cp .env.example .env
docker compose up --build -d --wait
docker compose ps
python3 scripts/demo.py --restart
```

The demo uses synthetic accounts. It books Alice and Rahul for tomorrow at 10 AM in Asia/Kolkata, adds Priya, moves the meeting to 11 AM and restarts **only the agent**. It then retrieves the attendees, asks for confirmation, cancels the meeting and checks its status through REST. The script prints the recorded steps. A successful run ends with `REST verified cancelled at version 4` followed by the trace. Omit `--restart` to keep the agent running throughout.

For a repeatable evaluation without restarting a service, use Python 3.13 and uv after the stack is healthy.

```sh
uv sync --locked
uv run --frozen python -m scripts.evaluate
```

The [evaluator](scripts/evaluate.py) discovers tools with the MCP SDK, checks an absent appointment, books a synthetic meeting, verifies idempotent replay and HTTP 409 over REST, then checks agent tool events, cancellation and database-backed history. Each successful run leaves one cancelled fixture and one conversation. The [failure suite](scripts/recovery.py) runs only in the disposable environment created by `scripts/check.sh`.

The default `demo` provider understands a [limited set of English requests](docs/AGENT.md). It needs no model credentials. Both modes use the actual MCP service and PostgreSQL. For broader language support, configure `LLM_PROVIDER=live`, `LLM_MODEL` and `LLM_API_KEY` in your local `.env` and run `docker compose up -d agent`. The live adapter uses an OpenAI-compatible Chat Completions endpoint and requests confirmation before each write. Live readiness also checks that the authenticated model catalog lists the configured model. The [Ollama guide](docs/AGENT.md#verify-with-ollama) covers a local model run.

The [1.4.4 review](docs/REVIEW_1_4_4.md) covers the latest fixes, measurements and limits. For an existing installation, see [the upgrade procedure](docs/REVIEW_1_4_4.md#upgrade). The [engineering review](docs/SCORECARD.md) discusses design tradeoffs.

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

See [REST and MCP examples](docs/INTERFACES.md) for a booking made over REST and changed by an independent MCP client. The [demo guide](docs/DEMO_GUIDE.md) includes a short interview walkthrough.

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

`scripts/check.sh` runs the full test suite with a fresh Compose project on loopback ports 18000–18002, exercises agent, MCP and database restarts and verifies that reads survive an audit-writer outage, combines coverage from the host and all three application processes, enforces at least 95% statement coverage, then removes only that test project's containers and volumes. Set `DOMESLY_LOAD_SECONDS=180` to add contested bookings and concurrent agent workflows. Override `TEST_API_PORT`, `TEST_MCP_PORT` and `TEST_AGENT_PORT` if necessary. For targeted integration tests against an already running **demo** stack, use `uv run --frozen pytest -q tests/test_mcp.py`. Integration tests create real synthetic records.

### Measure release performance

Run `scripts/check.sh --benchmark-replicas` for a three-minute test with two processes each of REST, MCP and the demo agent on ephemeral loopback ports. This mode needs Docker Compose 2.24.4 or later for the test override. It checks one shared rate limit, races the same operation over two independent MCP sessions, and switches agent replicas between messages. The generator submits four booking races and one two-turn conversation every second. `DOMESLY_LOAD_SECONDS` controls the run length.

Run `scripts/check.sh --benchmark-capacity` for a short test of read and booking throughput across two REST replicas. It increases concurrency from 4 to 64, sends a burst of 128 requests, then checks agent admission across two replicas. The [capacity check](scripts/capacity_check.py) verifies the final records, rate limits and audit counts in a disposable database.

Run `scripts/check.sh --benchmark-history` to time a single appointment with one committed change and 100,000 prior reads. After timing, the test reschedules that appointment 101 times and checks that both pages contain all 102 changes exactly once. It uses a disposable database.

Run `scripts/check.sh --benchmark` or `make benchmark` for a 180-second test in fresh containers without coverage tracing. It seeds 10,000 four-person appointments and compares first, deep-offset, cursor, overlap and MCP pages. Every two seconds, four pairs of organizers race to book shared guests while two people independently list their populated calendars and ask who is attending. The harness checks actual HTTP results against PostgreSQL audit and turn counts. It reports latency, throughput, concurrency, quota waits, CPU and memory. Missing Docker samples are reported as unavailable.

For a short check use `DOMESLY_LOAD_SECONDS=30 DOMESLY_LOAD_LANES=2 scripts/check.sh --benchmark`. Choose 1–5 simultaneous contested bookings. `DOMESLY_LOAD_INTERVAL_MS=0` runs consecutive batches within the per-actor rolling quotas. The [live-model benchmark](docs/AGENT.md#verify-with-ollama) is opt-in. The normal `scripts/check.sh` run includes tests and coverage tracing, so use the separate benchmark for release timings.

To stop the regular stack, run `docker compose down`. Named volumes retain credentials, appointments and conversations. Never discard individual password volumes while keeping the database. For startup problems inspect `docker compose ps -a` and `docker compose logs --tail 50 migrate api mcp agent`. Port overrides in `.env` change Compose bindings. Export matching port values in your shell before running the host demo.

## Scope

The local and hosted assessment environments each use a closed four-person directory. Optional attendees reserve calendar time too. Only organizers can edit an upcoming appointment. Members can view their appointments. Peak duration is eight hours, minimum five minutes. Cancellation is terminal. The service has no external calendar sync, recurring events, mail delivery, public sign-up or separate frontend. Live mode sends scheduling context to the configured provider. Use synthetic data.

## Engineering notes

- [Public deployment and evaluator](docs/HOSTED.md)
- [Architecture, schema and sequence diagrams](docs/ARCHITECTURE.md)
- [Design decisions and trade-offs](docs/DECISIONS.md)
- [Security controls and residual risks](docs/SECURITY.md)
- [Requirements and verification evidence](docs/REQUIREMENTS_MATRIX.md)
- [1.4.4 verification and migration](docs/REVIEW_1_4_4.md)
- [Operator retention procedure](docs/SECURITY.md#operator-retention)
- [1.4.2 verification and migration](docs/REVIEW_1_4_2.md)
- [1.4.1 verification and regressions](docs/REVIEW_1_4_1.md)
- [1.4.0 test report](docs/TEST_REPORT.md)
- [Version 1.4 changes and upgrade notes](docs/RELEASE_1_4.md)
- [Status and submission checklist](PROJECT_STATUS.md)
