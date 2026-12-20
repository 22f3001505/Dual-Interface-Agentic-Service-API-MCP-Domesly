# Domesly 1.3.0 status

Domesly provides 13 scheduling operations through REST and MCP, plus an agent that discovers and calls MCP tools. The default local demo needs no paid credentials. The live provider uses an OpenAI-compatible endpoint. The database remains private to Compose.

## Local result

**20 of 20 checks passed on the [local scorecard](docs/SCORECARD.md).** All four categories earned 250 points each. The fresh stack passed 257 tests with 96.59% statement coverage. The three-minute release workload completed 1,980 public requests without an unexpected outcome. Two local live model workflows passed after the corrections documented in the [verification report](docs/TEST_REPORT.md).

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

The [release notes](docs/RELEASE_1_3.md) connect the review findings to the code and tests. Use [the local engineering scorecard](docs/SCORECARD.md) to interpret the measurements. The original eight-part assessment remains in the Git history at `v1.2.0`. The new rubric gives the four requested categories equal weight.

## Scope and remaining limitations

This deployment uses a closed four-person directory, loopback ports and short-lived signed tokens. Only organizers can edit future appointments. Each live write and each demo cancellation requires confirmation. The offline planner understands the documented grammar. A live model can misunderstand an instruction, request clarification or time out. Review each proposed change.

The test evidence covers local execution, one live model family and a paced workload. Hosted CI, hosted providers, long-running load and public deployment remain unverified. Public enrollment, TLS, coordinated quotas, external calendars and automated business-record retention are outside the assignment. See [security and operational limits](docs/SECURITY.md).
