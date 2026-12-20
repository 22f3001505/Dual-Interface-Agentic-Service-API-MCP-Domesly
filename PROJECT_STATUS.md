# Dual Interface Agentic Service (API & MCP, (Domesly)) — 1.4.4 candidate

The service provides 13 scheduling operations through REST and MCP, plus an agent that discovers and calls MCP tools. The default local demo needs no paid credentials. The live provider uses an OpenAI-compatible endpoint. Compose keeps its PostgreSQL server on the private network. The hosted service uses Neon over verified TLS.

## Submission

- [Public repository](https://github.com/22f3001505/Dual-Interface-Agentic-Service-API-MCP-Domesly), [execution instructions](README.md) and [Compose file](docker-compose.yml)
- [End-to-end evaluation](scripts/evaluate.py), [database checks](tests/test_database.py) and [outage recovery](scripts/recovery.py)
- [REST](https://dual-interface-agentic-service-api-mcp-domesly.vercel.app/docs), [MCP](https://dual-interface-agentic-service-api-mcp-domesly.vercel.app/mcp) and [agent](https://dual-interface-agentic-service-api-mcp-domesly.vercel.app/agent/docs) on Vercel with Neon Free
- [Reviewer access](docs/HOSTED.md) and [GitHub Actions results](https://github.com/22f3001505/Dual-Interface-Agentic-Service-API-MCP-Domesly/actions/workflows/ci.yml)

The authenticated HTTPS evaluation discovered 13 tools, checked missing-resource and retry errors, verified a replay across interfaces, inspected a booking through the agent and confirmed cancellation. PostgreSQL-backed history showed the two expected changes. All readiness probes returned HTTP 200. Unauthenticated requests to protected resources returned 401.

## Submission verification

[GitHub Actions on `70bb5a4`](https://github.com/22f3001505/Dual-Interface-Agentic-Service-API-MCP-Domesly/actions/runs/50639350290) passed **597 tests** with **96.92% application statement coverage**, including the hosted adapter tests. The evaluator ran against a disposable Compose stack in CI and separately against Vercel. A read-only connection to Neon independently confirmed a cancelled appointment at version 2 and exactly one committed event for each change. These results describe the deployment before the project was renamed.

## Earlier local validation

The source at `1f838e9` passed 578 tests, with 96.93% application statement coverage. Both live-model scenarios passed at that revision. The [1.4.4 review](docs/REVIEW_1_4_4.md) records the test results, replica workload, live provider trials, upgrade checks and remaining limitations. See [1.4.3](docs/REVIEW_1_4_3.md) for the previous measurements.

**Upgrade** — Send the `proposal_id` from the specific preview with an affirmative or negative reply. Version 1.4.4 expects revision `0007`. Rebuild all three services together using the [upgrade instructions](docs/REVIEW_1_4_4.md#upgrade).

## Submission checklist

- [x] Runnable source, environment template, locked dependencies and Docker Compose
- [x] Versioned REST API with OpenAPI and an MCP Streamable HTTP server
- [x] Transactional scheduling, availability, membership, idempotency and history
- [x] PostgreSQL schema, Alembic, least-privilege roles, row-level policies and query parsing
- [x] Natural-language tool discovery, confirmation, persistent memory and sanitized step records
- [x] Tests covering duplicate requests, concurrent REST and MCP changes, outage recovery and real model behavior
- [x] Reproducible latency, CPU and memory measurements with a separate release benchmark
- [x] GitHub Actions configuration, strict mypy and a 95% application statement coverage threshold
- [x] [Architecture and diagrams](docs/ARCHITECTURE.md), [decisions](docs/DECISIONS.md), [security](docs/SECURITY.md), [requirements](docs/REQUIREMENTS_MATRIX.md) and [verification](docs/REVIEW_1_4_4.md)
- [x] [Demo walkthrough and interview questions](docs/DEMO_GUIDE.md)

## Scope and remaining limitations

Each deployment uses four synthetic identities and short-lived signed tokens. Compose binds to loopback. Vercel exposes HTTPS. Only organizers can edit future appointments. Every live write requires confirmation. Demo mode asks before cancellations, member edits resumed from a name correction and direct edits to an older selection without a version. The offline planner understands the documented grammar. A live model can misunderstand an instruction, request clarification or time out. Review each proposed change.

The test evidence covers local Docker execution, one local model family, a one-minute workload with two replicas per adapter and a separate capacity test. GitHub Actions and the public demo were exercised. Hosted model providers, prolonged saturation and multi-region failover remain unverified. Public enrollment and external calendars are outside the assignment. Existing installations retain business records until an operator applies a [retention policy](docs/SECURITY.md#operator-retention). Admission timeouts return 503. Other admission storage failures cause replicas to enforce separate local limits temporarily. If both audit stores fail, scheduling reads return 503 and unsuccessful attempts may lose their audit record.
