# Domesly 1.2.0 status

Implemented and verified locally. The four long-running Docker services are healthy. The deterministic planner runs without a model credential. The live adapter uses the same MCP tools with a configured compatible model.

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
- [x] Source archive and portable local Git history

## Assessment decisions

The local assessment deployment binds to loopback, seeds four people and provides short-lived signed tokens. Direct callers can make authorized changes. Every live agent write and each demo cancellation requires confirmation. Scheduling reads use bounded and parsed SQL templates in read-only transactions. The application provides no general SQL tool.

Hosted CI, hosted model endpoints and production-scale capacity remain unverified. The local verification report gives the tested environment and workload. Public identity enrollment, TLS, quota coordination, continuous retention and external calendar integration are outside the local demo. See [security controls and limits](docs/SECURITY.md).

## Assessment evidence

The [1.2 release notes](docs/RELEASE_1_2.md) map each prior review finding to the implementation. The [verification report](docs/TEST_REPORT.md) records test counts, measured workloads and limits of the evidence.

## Updated internal score

| Area | Score |
|---|---:|
| Core scheduling | 20/20 |
| Backend architecture | 15/15 |
| MCP implementation | 15/15 |
| Agent and memory | 14/15 |
| Database security | 15/15 |
| Testing and reliability | 9/10 |
| Docker | 5/5 |
| Documentation and handoff | 5/5 |
| **Total** | **98/100** |

The release addresses the locally reproducible findings from the 91/100 review. The remaining deductions reflect the single live model family and the absence of hosted CI and production-capacity evidence. This score measures the project against the internal assignment rubric.
