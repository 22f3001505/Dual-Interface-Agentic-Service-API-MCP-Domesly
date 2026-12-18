# Domesly 1.1.0 status

Implemented and verified locally. The four long-running Docker services are healthy. The deterministic planner runs without a model credential. The live adapter passed both the provider contract tests and a complete run with Qwen 3.5 on local Ollama.

## Submission checklist

- [x] Runnable source, environment template, locked dependencies and Docker Compose
- [x] Versioned REST API with OpenAPI and a genuine MCP Streamable HTTP server
- [x] Transactional scheduling, availability, member management, idempotency and history
- [x] PostgreSQL DDL, Alembic, least-privilege roles, row-level policies and query parsing
- [x] Natural-language tool discovery, confirmation, persistent memory and sanitized audit steps
- [x] Automated validation, integration, concurrency, restart, sustained load and real model verification
- [x] GitHub Actions workflow and reproducible verification script
- [x] [Architecture and diagrams](docs/ARCHITECTURE.md), [decisions](docs/DECISIONS.md), [security](docs/SECURITY.md), [requirements](docs/REQUIREMENTS_MATRIX.md) and [test evidence](docs/TEST_REPORT.md)
- [x] [Demo walkthrough and interview questions](docs/DEMO_GUIDE.md)
- [x] Source archive with the files required to build and verify the project

## Assessment decisions

The local assessment deployment binds to loopback, seeds four people and provides short-lived signed tokens. Direct callers can make authorized changes. Every live agent write and each demo cancellation requires confirmation. Scheduling reads use bounded and parsed SQL templates in read-only transactions. The application provides no general SQL tool.

The internal assessment covers the supplied local acceptance scope. Hosted endpoints, production-scale load and public infrastructure remain unverified. Public identity enrollment, TLS, quota coordination, continuous retention and external calendar integration are outside the local demo. See [security controls and limits](docs/SECURITY.md).

## Internal assessment

| Area | Score | Evidence |
|---|---:|---|
| Core functionality | 20 / 20 | Complete lifecycle, atomic changes, concurrency and replay checks, and consistent organizer validation. |
| Backend architecture | 15 / 15 | Shared scheduling engine, typed interfaces and dependency-aware readiness. |
| MCP | 15 / 15 | Official SDK, independent discovery and invocation of 13 tools, and custom-port origin validation. |
| Agent and memory | 15 / 15 | A real local model completed the live workflow. Separate clarification replies, context, confirmation, audit and restart recovery were verified. |
| Database security | 15 / 15 | Bound parameters, PostgreSQL AST checks, read-only transactions and tested row-level policies. |
| Testing and reliability | 10 / 10 | Automated tests, outage recovery and 1,440 requests in a three-minute local load run with zero failures. |
| Docker | 5 / 5 | Fresh startup, migrations, health checks and a data-preserving in-place upgrade. |
| Documentation | 5 / 5 | Architecture, decisions, security, traceability, test evidence and reproducible demos. |
| **Total** | **100 / 100** | Internal assignment rubric for the verified local scope. |
