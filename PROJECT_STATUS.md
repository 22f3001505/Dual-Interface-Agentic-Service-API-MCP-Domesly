# Domesly 1.4.0 status

Domesly provides 13 scheduling operations through REST and MCP, plus an agent that discovers and calls MCP tools. The default local demo needs no paid credentials. The live provider uses an OpenAI-compatible endpoint. The database remains private to Compose.

## Local validation

The [test report](docs/TEST_REPORT.md) covers the isolated suite, dependency failures, real model workflows, populated calendar pages and mixed traffic. The [engineering review](docs/SCORECARD.md) covers risks the suite cannot settle. Earlier checklist totals have been retired. In particular, the previous checklist passed while stale confirmations could target the wrong meeting.

**Compatibility change** — Send the `proposal_id` from the specific preview with an affirmative or negative reply. Upgrade all three services together using the [1.4 instructions](docs/RELEASE_1_4.md).

## Submission checklist

- [x] Runnable source, environment template, locked dependencies and Docker Compose
- [x] Versioned REST API with OpenAPI and an MCP Streamable HTTP server
- [x] Transactional scheduling, availability, membership, idempotency and history
- [x] PostgreSQL schema, Alembic, least-privilege roles, row-level policies and query parsing
- [x] Natural-language tool discovery, confirmation, persistent memory and sanitized step records
- [x] Tests covering duplicate requests, concurrent REST and MCP changes, outage recovery and real model behavior
- [x] Reproducible latency, CPU and memory measurements with a separate release benchmark
- [x] GitHub Actions configuration, strict mypy and a 95% application statement coverage threshold
- [x] [Architecture and diagrams](docs/ARCHITECTURE.md), [decisions](docs/DECISIONS.md), [security](docs/SECURITY.md), [requirements](docs/REQUIREMENTS_MATRIX.md) and [verification](docs/TEST_REPORT.md)
- [x] [Demo walkthrough and interview questions](docs/DEMO_GUIDE.md)

## Scope and remaining limitations

This deployment uses a closed four-person directory, loopback ports and short-lived signed tokens. Only organizers can edit future appointments. Every live write requires confirmation. Demo mode asks before cancellations and member edits resumed from a name correction. The offline planner understands the documented grammar. A live model can misunderstand an instruction, request clarification or time out. Review each proposed change.

The test evidence covers local execution, one live model family and a paced workload. Hosted CI, hosted providers, long-running load and public deployment remain unverified. Public enrollment, TLS, coordinated quotas, external calendars and automated business-record retention are outside the assignment. See [security and operational limits](docs/SECURITY.md).
