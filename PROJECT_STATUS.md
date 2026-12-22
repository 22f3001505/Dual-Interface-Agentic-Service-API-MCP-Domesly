# Dual Interface Agentic Service (API & MCP, (Domesly)) — 1.8.1

## Submission checklist

- [x] [Setup and execution](README.md#start-locally) with [Docker Compose](docker-compose.yml) and an [environment template](.env.example)
- [x] [REST, MCP and agent examples](docs/INTERFACES.md) with a [multi-turn restart demo](docs/DEMO_GUIDE.md)
- [x] [End-to-end evaluator](scripts/evaluate.py), [database checks](tests/test_database.py) and [recovery tests](scripts/recovery.py)
- [x] [Mock calendar partner](docs/INTEGRATIONS.md) and [webhook, token refresh, rate limit and retry tests](tests/test_calendar_integration.py)
- [x] [Public calendar](https://domesly.vercel.app/app/), [connected browser test](frontend/e2e/connected.spec.ts) and [hosted endpoints and access instructions](docs/HOSTED.md)

[Requirements and evidence](docs/REQUIREMENTS_MATRIX.md) · [Test report](docs/TEST_REPORT.md) · [GitHub Actions](https://github.com/22f3001505/Dual-Interface-Agentic-Service-API-MCP-Domesly/actions/workflows/ci.yml)

## Known limits

The hosted demo uses four synthetic accounts and a [limited English planner](docs/AGENT.md). The calendar partner is simulated. Recurring events, email delivery, public sign-up and external calendar sync are outside the demo. A write with a missing receipt may need the next authenticated message to reconcile its outcome.

Before using customer data, plan for enrollment and revocation, backup retention, failover, sustained hosted load testing and alerting. See the [security controls](docs/SECURITY.md), [restore drill](docs/HOSTED.md#verify-a-hosted-snapshot) and [deployment boundaries](docs/HOSTED.md#deployment-boundaries).
