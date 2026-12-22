# Dual Interface Agentic Service (API & MCP, (Domesly)) — 1.8.1

## Submission checklist

- [x] [Black-and-white calendar](https://dual-interface-agentic-service-api-mcp-domesly.vercel.app/app/) with [local setup](README.md#run-the-frontend-locally) and [connected browser test](frontend/e2e/connected.spec.ts)
- [x] [Public repository](https://github.com/22f3001505/Dual-Interface-Agentic-Service-API-MCP-Domesly) with [setup and upgrade instructions](README.md)
- [x] [Docker Compose](docker-compose.yml) for PostgreSQL, migrations, REST, MCP and the agent, with an [environment template](.env.example)
- [x] [End-to-end evaluator](scripts/evaluate.py), [restart demo](docs/DEMO_GUIDE.md), [database checks](tests/test_database.py) and [failure recovery](scripts/recovery.py)
- [x] [Partner integration and mock setup](docs/INTEGRATIONS.md), [integration tests](tests/test_calendar_integration.py) and [live simulation](https://dual-interface-agentic-service-api-mcp-domesly.vercel.app/demo/integrations)
- [x] Public [REST](https://dual-interface-agentic-service-api-mcp-domesly.vercel.app/docs), [MCP](https://dual-interface-agentic-service-api-mcp-domesly.vercel.app/mcp) and [agent](https://dual-interface-agentic-service-api-mcp-domesly.vercel.app/agent/docs) on Vercel with Neon PostgreSQL. See [access instructions](docs/HOSTED.md) for authentication.

[Requirements and evidence](docs/REQUIREMENTS_MATRIX.md) · [Test report](docs/TEST_REPORT.md) · [GitHub Actions](https://github.com/22f3001505/Dual-Interface-Agentic-Service-API-MCP-Domesly/actions/workflows/ci.yml)

## Deployment limits

The demo uses four synthetic identities and a limited [English grammar](docs/AGENT.md). Live mode requires a configured model and user confirmation for writes. A scheduling change without a saved receipt may require the next authenticated message to reconcile its outcome.

[Public checks](docs/HOSTED.md#public-checks) cover the short Vercel URL, including the assistant. Operators can provision a [managed directory](docs/SECURITY.md#operator-managed-accounts) for separate installations. The [hosted restore drill](docs/HOSTED.md#verify-a-hosted-snapshot) verified a logical snapshot in a fresh, isolated database. Real customer use still requires enrollment, operational revocation, backup retention, failover, sustained hosted load testing and alerting. See [security controls](docs/SECURITY.md) and [hosted limitations](docs/HOSTED.md#deployment-boundaries).
