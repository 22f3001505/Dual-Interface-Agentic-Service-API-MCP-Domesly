# Dual Interface Agentic Service (API & MCP, (Domesly))

Book, reschedule and cancel appointments, manage attendees and check availability through REST or Model Context Protocol (MCP). Both interfaces expose the same 14 operations. The conversational agent discovers MCP tools, calls them over Streamable HTTP and records each turn in PostgreSQL.

[Calendar](https://domesly.vercel.app/app/) · [REST docs](https://domesly.vercel.app/docs) · [MCP endpoint](https://domesly.vercel.app/mcp) · [Agent docs](https://domesly.vercel.app/agent/docs) · [CI results](https://github.com/22f3001505/Dual-Interface-Agentic-Service-API-MCP-Domesly/actions/workflows/ci.yml)

## Live testing

- **Try the calendar** in the browser. Choose **Book a meeting**, confirm the preview, then ask “Move it to tomorrow at 5 PM” and “Who is attending?” The demo workspace stores samples in your browser.
- **Test the backend** with a [hosted token](docs/HOSTED.md#for-reviewers) or run the local demo below. The deployed agent uses the deterministic demo planner, MCP and Neon PostgreSQL. An unauthenticated request to `/mcp` returns HTTP 401.
- **Run the [integration demo](https://domesly.vercel.app/demo/integrations)** without a token. It simulates a signed webhook, token refresh, rate limiting and a dead-letter queue retry. Look for `"verified": true` and one delivered event.

## Start locally

Use Docker Compose 2.20.2+ and Python 3.10+ for the demo script. The first start generates credentials and creates four synthetic users. No model key is required. For an existing database, follow the [upgrade steps](#upgrade-an-existing-installation).

```sh
git clone https://github.com/22f3001505/Dual-Interface-Agentic-Service-API-MCP-Domesly.git
cd Dual-Interface-Agentic-Service-API-MCP-Domesly
cp .env.example .env
docker compose up --build -d --wait
docker compose ps
python3 scripts/demo.py --restart
```

The [demo](docs/DEMO_GUIDE.md) books a meeting with Rahul, adds Priya, reschedules, restarts the agent and checks that it remembers the attendees. After confirmation it cancels the meeting. Expect **`REST verified cancelled at version 4`**.

| Service | Local address | Example |
|---|---|---|
| REST | [Swagger UI](http://127.0.0.1:8000/docs) | [Book an appointment](docs/INTERFACES.md#try-both-interfaces-on-one-appointment) |
| MCP | `http://127.0.0.1:8001/mcp` | [Manage attendees and cancel](docs/INTERFACES.md#try-both-interfaces-on-one-appointment) |
| Agent | [Swagger UI](http://127.0.0.1:8002/docs) | [Start a conversation](docs/INTERFACES.md#start-a-conversation) |

Each service exposes `/health/live` and `/health/ready`. PostgreSQL stays on the private Compose network. If startup fails, check `docker compose ps -a` and `docker compose logs --tail 50 migrate api mcp agent`. Use `docker compose down` to stop the stack and retain its data.

The demo planner supports [specific English requests](docs/AGENT.md). For broader language support, [configure a live model](docs/AGENT.md#configure-a-live-model) or [try Ollama](docs/AGENT.md#verify-with-ollama). Use synthetic data. The live provider receives scheduling context.

## Run the frontend locally

With Node.js 22.12+ and npm, run these commands from the repository root.

```sh
npm --prefix frontend ci
npm --prefix frontend run dev
```

Open [the calendar](http://127.0.0.1:5173/app/). To connect to the local backend, start Compose and run `docker compose run --rm -T --no-deps bootstrap token Alice` in a second terminal. Paste the one-hour token into **Account and connections**. Keep it private. Reloading clears the token. The connected demo agent can book immediately.

Vite proxies REST and agent requests to ports 8000 and 8002. If you change ports in `.env`, export the matching port variables before starting Vite or running the demo.

## Develop and verify

Use Python 3.13 and [uv](https://docs.astral.sh/uv/). CI uses uv 0.13.16. Run from the repository root.

```sh
uv sync --locked
uv run --frozen pytest -q -m 'not integration'
scripts/check.sh
```

The [full check](scripts/check.sh) starts a disposable Compose stack, tests retries, outages, restart recovery and PostgreSQL restore, enforces 95% statement coverage and removes the stack. It uses ports 18000–18002 by default. Override them with `TEST_API_PORT`, `TEST_MCP_PORT` and `TEST_AGENT_PORT`.

- Run `uv run --frozen python -m scripts.evaluate` against a running local stack to verify tool calls, replay, conflict handling and history. It leaves a cancelled fixture and its conversation.
- Run `uv run --frozen python -m scripts.probe` to check the public calendar, API, MCP and agent without credentials.
- See the [test report](docs/TEST_REPORT.md#reproduce-the-checks) for the frontend build, connected browser test, static checks and benchmarks.

## Upgrade an existing installation

Preserve the original `.env`, Compose project name and credential, database and audit volumes. If you used the old default, set `COMPOSE_PROJECT_NAME=domesly`. Back up PostgreSQL and let active messages finish before upgrading. Index creation can block writes.

```sh
docker compose stop agent api mcp
docker compose up --build -d --wait
docker compose ps -a
```

Version 1.8.1 requires schema `0007`. Check that `bootstrap` and `migrate` exited successfully and the four long-running services are healthy. Request fresh previews for decisions created before `0003`. Reconcile pending operations before downgrading from `0007`, which drops the private receipt column.

## Documentation

- [Architecture and diagrams](docs/ARCHITECTURE.md) · [Design decisions](docs/DECISIONS.md) · [Security and retention](docs/SECURITY.md)
- [Interface reference](docs/INTERFACES.md) · [Mock calendar integration](docs/INTEGRATIONS.md) · [Hosted deployment](docs/HOSTED.md)
- [Requirements and tests](docs/REQUIREMENTS_MATRIX.md) · [Verification results](docs/TEST_REPORT.md) · [Submission checklist](PROJECT_STATUS.md)
