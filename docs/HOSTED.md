# Testing the Vercel deployment

[Open the calendar](https://dual-interface-agentic-service-api-mcp-domesly.vercel.app/app/) to try the browser demo. To connect to the hosted backend, open the account menu and paste an operator-issued token. Browser navigation to the root opens the calendar. HTTP clients can retrieve the service index with `Accept: application/json`. Use only synthetic data. The public installation uses the deterministic demo planner. See the [agent guide](AGENT.md) for accepted phrases and the separate live-model option.

| Interface | Public address | Test |
|---|---|---|
| REST | [Swagger UI](https://dual-interface-agentic-service-api-mcp-domesly.vercel.app/docs) · [OpenAPI](https://dual-interface-agentic-service-api-mcp-domesly.vercel.app/openapi.json) | [REST readiness](https://dual-interface-agentic-service-api-mcp-domesly.vercel.app/health/ready) |
| MCP | [Streamable HTTP](https://dual-interface-agentic-service-api-mcp-domesly.vercel.app/mcp) | [MCP readiness](https://dual-interface-agentic-service-api-mcp-domesly.vercel.app/mcp/health/ready) |
| Agent | [Swagger UI](https://dual-interface-agentic-service-api-mcp-domesly.vercel.app/agent/docs) · [OpenAPI](https://dual-interface-agentic-service-api-mcp-domesly.vercel.app/agent/openapi.json) | [Agent readiness](https://dual-interface-agentic-service-api-mcp-domesly.vercel.app/agent/health/ready) |

The [integration demo](https://dual-interface-agentic-service-api-mcp-domesly.vercel.app/demo/integrations) runs a synthetic signed event through an isolated mock partner. It requires no credentials. See the [integration guide](INTEGRATIONS.md) for the local relay.

## Public checks

The [short URL](https://domesly.vercel.app/app/) opens a **Demo workspace**. Its assistant uses a local calendar and never needs a token. The **Agent connected** label appears after signing in and identifies the server-backed conversation. Both use bounded English commands. A connected booking can commit when you send it. Always use sample names and times.

Run the [public Vercel checks](https://github.com/22f3001505/Dual-Interface-Agentic-Service-API-MCP-Domesly/actions/workflows/hosted.yml) on demand or use the following commands locally. No operator token is involved. The browser suite uses isolated browser profiles and fixed dates, and the phone scenario invokes the deployed partner simulator.

```bash
uv run --frozen python -m scripts.probe --version 1.8.0
uv run --frozen python -m scripts.probe --origin https://dual-interface-agentic-service-api-mcp-domesly.vercel.app
cd frontend
npm ci
npx playwright install chromium
npx playwright test --config hosted.config.ts
```

A cold database may take a few seconds to resume. The probe reports an initial 503 from a readiness endpoint and retries it once. It checks the full simulated event sequence, including a single delivery after recovery. It exits unsuccessfully for missing assets, a changed authentication requirement or an unexpected result.

## For reviewers

The service index, specifications and probes are public. Scheduling requests and the MCP handshake need a one-hour bearer token from the deployment operator. Opening `/mcp` in a browser without credentials should return HTTP 401. Use an MCP client with Streamable HTTP and the `Authorization: Bearer <token>` header. In Swagger, select **Authorize** and paste just the token. A local Compose token uses a different signing key.

Once you have the token, run these commands in a Bash shell inside the checkout. They keep credentials out of shell history.

```bash
uv sync --locked
BASE=https://dual-interface-agentic-service-api-mcp-domesly.vercel.app
curl -fsS "$BASE/health/ready"
curl -fsS "$BASE/mcp/health/ready"
curl -fsS "$BASE/agent/health/ready"
read -rs -p 'Reviewer token: ' DOMESLY_TOKEN
echo
export DOMESLY_TOKEN
uv run --frozen python -m scripts.evaluate \
  --api-url "$BASE" --mcp-url "$BASE" --agent-url "$BASE/agent"
unset DOMESLY_TOKEN
```

A successful run reports MCP discovery, a missing-record error, a new booking, replay, rejection of a changed payload, agent confirmation and two committed history entries. It leaves a cancelled synthetic appointment and its conversation for inspection. When a probe returns 503 after inactivity, wait a few seconds and check readiness again. For an interrupted write, look up the printed operation UUID using `GET /api/v1/operations/{operation_id}` before starting another evaluation.

You can also run the whole evaluation locally from the [Docker setup](../README.md) using the locally issued token, without access to the hosted account.

## For the deployment operator

On the operator machine, the deployment-specific private key lives under `.domesly/production/private` outside Git and the deployment bundle. To issue a fresh token for Alice, run the following in a private terminal from the repository root. Share only the resulting short-lived token through a private channel. It grants the evaluator full scheduling access as that synthetic user.

```sh
DOMESLY_SECRETS="$PWD/.domesly/production" uv run --frozen python -m scripts.bootstrap token Alice
```

To test without displaying the token, use this command on the operator machine.

```sh
BASE=https://dual-interface-agentic-service-api-mcp-domesly.vercel.app
DOMESLY_TOKEN="$(DOMESLY_SECRETS="$PWD/.domesly/production" uv run --frozen python -m scripts.bootstrap token Alice)" \
  uv run --frozen python -m scripts.evaluate \
  --api-url "$BASE" --mcp-url "$BASE" --agent-url "$BASE/agent"
```

## Reproduce a separate installation

1. Create a separate Vercel project and dedicated Neon PostgreSQL instance. The assessed installation uses the free plan in `iad1`. Create an empty database named `domesly` in that instance. The migration owner needs permission to create roles and the `btree_gist` extension. The role names `agent`, `reader` and `writer` must be unused on a new instance.
2. Run `uv sync --locked`, set the operator directory below and initialize keys once. Use a **new** private directory per deployment. Back it up securely. Keep the same keys and role passwords on subsequent deployments.
3. Set the direct Neon host and owner login, then enter the database owner password through the hidden prompt. The owner runs migrations only. The example uses Bash and keeps secrets out of arguments and shell history.

```bash
umask 077
export DOMESLY_SECRETS="$PWD/.domesly/production"
uv run --frozen python -m scripts.bootstrap init
export DOMESLY_NEON_HOST='replace-with-direct-endpoint.neon.tech'
export DOMESLY_MIGRATION_USER='neondb_owner'
read -rs -p 'Database owner password: ' OWNER_PASSWORD
echo
chmod 600 "$DOMESLY_SECRETS/admin/password"
printf %s "$OWNER_PASSWORD" > "$DOMESLY_SECRETS/admin/password"
unset OWNER_PASSWORD
uv run --frozen alembic upgrade head
unset DOMESLY_MIGRATION_USER
```

4. Select the intended project with `vercel link`. If the marketplace added administrative database variables, disconnect the project’s automatic resource binding after migration and retain the database. Verify that the production environment contains no database owner credentials. Use these five production variables, passing values through standard input.

```bash
printf %s "$DOMESLY_NEON_HOST" | vercel env add DOMESLY_NEON_HOST production --sensitive
vercel env add DOMESLY_VERIFY_PEM production --sensitive < "$DOMESLY_SECRETS/public/verification.pem"
for role in reader writer agent; do
  upper=$(printf %s "$role" | tr '[:lower:]' '[:upper:]')
  vercel env add "DOMESLY_${upper}_PASSWORD" production --sensitive < "$DOMESLY_SECRETS/$role/password"
done
```

5. Build the frontend with `npm --prefix frontend ci` and `npm --prefix frontend run build` using Node.js 22.12 or newer. Include `frontend/dist/` in the deployment alongside the Python files. To keep developer files out of the upload, stage only `app/` Python sources, `index.py`, `pyproject.toml`, `uv.lock`, `vercel.json` and `frontend/dist/` in a clean directory and link that directory to the intended Vercel project. Run `vercel deploy --prod` from the staging directory. For a custom alias set `DOMESLY_PUBLIC_HOST` to its exact hostname. Separate multiple hostnames with commas. Verify all three probes and run the evaluator with the new base URL. The submitted deployment was published through the Vercel CLI. GitHub Actions runs verification on pushes and pull requests. It does not publish to Vercel.

## Verify a hosted snapshot

Only the operator runs this check on a trusted machine with Docker, PostgreSQL 18 client tools, the direct Neon host, migration username and local admin credential file configured as for migration. Set `DOMESLY_NEON_HOST`, `DOMESLY_MIGRATION_USER` and `DOMESLY_SECRETS` in the operator shell. Keep those values out of the repository and CI.

```bash
uv run --frozen python -m scripts.verify_restore --pg-dump /path/to/pg_dump
```

The [restore drill](../scripts/verify_restore.py) exports a consistent read-only snapshot to a private temporary file and loads it into a fresh network-isolated PostgreSQL container. It checks the schema revision, row counts for all ten tables, selected grants, policy count and three role readiness queries. The local container and temporary dump are disposable. Plan separate retention, credential recovery and failover drills for a real deployment.

## Deployment boundaries

The [Vercel Python entry point](../index.py) dispatches to the same [REST, MCP and agent applications](../app/hosted.py) in a single ASGI function. The hosted agent calls the authenticated MCP transport with the official SDK in-process. Compose uses separate processes on a private network. Only the deployment operator holds the signing key. Vercel holds the public verification key and three scoped PostgreSQL passwords. The hosted runtime shares one process trust boundary across those roles.

Connections use TLS with certificate and host verification. Hosted pools use at most two connections per role per instance. The database enforces the role limits across instances. Hosted admission permits five seconds for a cold database transaction and 7.5 seconds including the local queue. The Compose limits are 500 ms and three seconds respectively.

Serverless maintenance can pause while idle. The next authenticated turn can recover a pending change. The hosted function has no volume-backed SQLite audit queue. If a read audit cannot be stored in PostgreSQL, the public deployment withholds the data. Compose additionally supports durable local buffering. The public endpoint is an assessment environment with four shared synthetic identities. The optional operator-managed directory requires a coordinated rollout. Before serving customer data, establish enrollment and revocation procedures, continuous monitoring with alerts, retained backups, failover and durable scheduled maintenance.
