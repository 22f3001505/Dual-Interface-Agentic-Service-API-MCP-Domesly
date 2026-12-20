# Domesly 1.4.2 candidate

Domesly provides 13 scheduling operations through REST and MCP, plus an agent that discovers and calls MCP tools. The default local demo needs no paid credentials. The live provider uses an OpenAI-compatible endpoint. The database remains private to Compose.

## Local validation

The final candidate passed 449 tests with 97.22% application statement coverage. The local Qwen 3.5 4B run passed both live workflows, with initial booking previews taking 48 and 43 seconds. The [1.4.2 report](docs/REVIEW_1_4_2.md) covers the latest fixes and verification. The [1.4.1 review](docs/REVIEW_1_4_1.md) covers previous checks. The [1.4.0 report](docs/TEST_REPORT.md) preserves the baseline, including earlier live model and upgrade results. The [engineering review](docs/SCORECARD.md) explains remaining tradeoffs.

**Compatibility change** — Send the `proposal_id` from the specific preview with an affirmative or negative reply. Version 1.4.2 expects revision `0005`. Rebuild all three services together using the [upgrade instructions](docs/REVIEW_1_4_2.md#upgrade).

## Submission checklist

- [x] Runnable source, environment template, locked dependencies and Docker Compose
- [x] Versioned REST API with OpenAPI and an MCP Streamable HTTP server
- [x] Transactional scheduling, availability, membership, idempotency and history
- [x] PostgreSQL schema, Alembic, least-privilege roles, row-level policies and query parsing
- [x] Natural-language tool discovery, confirmation, persistent memory and sanitized step records
- [x] Tests covering duplicate requests, concurrent REST and MCP changes, outage recovery and real model behavior
- [x] Reproducible latency, CPU and memory measurements with a separate release benchmark
- [x] GitHub Actions configuration, strict mypy and a 95% application statement coverage threshold
- [x] [Architecture and diagrams](docs/ARCHITECTURE.md), [decisions](docs/DECISIONS.md), [security](docs/SECURITY.md), [requirements](docs/REQUIREMENTS_MATRIX.md) and [verification](docs/REVIEW_1_4_2.md)
- [x] [Demo walkthrough and interview questions](docs/DEMO_GUIDE.md)

## Scope and remaining limitations

This deployment uses a closed four-person directory, loopback ports and short-lived signed tokens. Only organizers can edit future appointments. Every live write requires confirmation. Demo mode asks before cancellations, member edits resumed from a name correction and direct edits to an older selection without a version. The offline planner understands the documented grammar. A live model can misunderstand an instruction, request clarification or time out. Review each proposed change.

The test evidence covers local execution, one live model family and a paced workload. Hosted CI, hosted providers, long-running load and public deployment remain unverified. Public enrollment, TLS, coordinated quotas, external calendars and automated business-record retention are outside the assignment. See [security and operational limits](docs/SECURITY.md).
