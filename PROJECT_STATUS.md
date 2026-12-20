# Domesly 1.4.3 candidate

Domesly provides 13 scheduling operations through REST and MCP, plus an agent that discovers and calls MCP tools. The default local demo needs no paid credentials. The live provider uses an OpenAI-compatible endpoint. The database remains private to Compose.

## Local validation

The source at `b709ca0` passed 536 tests, with 97.33% application statement coverage. Both live scenarios passed on the final implementation. The [1.4.3 review](docs/REVIEW_1_4_3.md) records the test results, replica workload, live provider trials, upgrade checks and remaining limitations. See [1.4.2](docs/REVIEW_1_4_2.md) for the previous measurements.

**Compatibility change** — Send the `proposal_id` from the specific preview with an affirmative or negative reply. Version 1.4.3 expects revision `0006`. Rebuild all three services together using the [upgrade instructions](docs/REVIEW_1_4_3.md#upgrade).

## Submission checklist

- [x] Runnable source, environment template, locked dependencies and Docker Compose
- [x] Versioned REST API with OpenAPI and an MCP Streamable HTTP server
- [x] Transactional scheduling, availability, membership, idempotency and history
- [x] PostgreSQL schema, Alembic, least-privilege roles, row-level policies and query parsing
- [x] Natural-language tool discovery, confirmation, persistent memory and sanitized step records
- [x] Tests covering duplicate requests, concurrent REST and MCP changes, outage recovery and real model behavior
- [x] Reproducible latency, CPU and memory measurements with a separate release benchmark
- [x] GitHub Actions configuration, strict mypy and a 95% application statement coverage threshold
- [x] [Architecture and diagrams](docs/ARCHITECTURE.md), [decisions](docs/DECISIONS.md), [security](docs/SECURITY.md), [requirements](docs/REQUIREMENTS_MATRIX.md) and [verification](docs/REVIEW_1_4_3.md)
- [x] [Demo walkthrough and interview questions](docs/DEMO_GUIDE.md)

## Scope and remaining limitations

This deployment uses a closed four-person directory, loopback ports and short-lived signed tokens. Only organizers can edit future appointments. Every live write requires confirmation. Demo mode asks before cancellations, member edits resumed from a name correction and direct edits to an older selection without a version. The offline planner understands the documented grammar. A live model can misunderstand an instruction, request clarification or time out. Review each proposed change.

The test evidence covers local Docker execution, one local model family and a three-minute workload with two replicas per adapter. Hosted CI, hosted providers, prolonged saturation and public deployment remain unverified. Public enrollment, TLS and external calendars are outside the assignment. Existing installations retain business records until an operator applies a [retention policy](docs/SECURITY.md#operator-retention). When PostgreSQL admission fails, each replica temporarily enforces its own quota. If both the writer and the local audit queue fail, read and failure audit records can be lost.
