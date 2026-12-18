# Domesly 1.1 verification

The local environment used ARM64 macOS, Docker Engine 29.1.3, Docker Compose 5.0.0 and PostgreSQL 17.12. MCP client and server used the Python SDK 1.30.0 and negotiated protocol `2025-11-25`.

| Check | Observed result |
|---|---|
| Automated suite | **177 passed**, including 34 integration tests and 143 isolated tests. Zero failures or skips. |
| Application statement coverage | **96.00%** across the test process and application containers. The suite exercised 1,558 of 1,623 application statements. |
| Clean startup | Bootstrap and Alembic completed. REST, MCP, the agent and PostgreSQL all reported healthy. |
| Upgrade from 1.0 | Existing volumes advanced from Alembic 0001 to 0002. Counts stayed at 20 appointments, 9 conversations and 202 audit events across the migration. |
| MCP | An independent client discovered and used all 13 tools. Tests covered payload parity, replay, non-default loopback port origins and access control. |
| Database isolation | Direct role tests confirmed that an outsider could neither see protected rows nor cancel another organizer’s meeting. Actor visibility cleared at transaction boundaries. |
| Agent restart | The offline flow recalled the same attendees after restart. REST verified its confirmed cancellation at version 4. |
| Dependency restart | The agent became unready during an MCP outage and recovered. REST did the same during a PostgreSQL outage. Liveness stayed up and committed audit records persisted. |
| Real model | Qwen 3.5 4B on Ollama 0.40.22 drove discovery, user lookup and availability, proposed a booking and supplied the authenticated follow-up. The smoke script confirmed the proposal and verified the stored title, times and roster through REST. |
| Sustained scheduling | 360 workflows and 1,440 REST requests in 180 seconds with zero failures. Each workflow booked, replayed the write and read it back concurrently, then cancelled. The local run observed 2,435 ms p95 end-to-end workflow latency. |
| Static verification | Ruff lint and formatting, mypy and uv lock consistency passed. The Python package audit found no known vulnerabilities at the time of the check. |

The automated provider contract test uses simulated model responses. The separate Ollama check used the actual local model through the same live adapter. The sustained scheduling run was paced at four workflows every two seconds with up to eight simultaneous requests. Its latency describes this laptop and run. Hosted model endpoints, GitHub-hosted CI execution, production-scale throughput and disaster recovery remain unverified.

## Reproduce

```sh
uv sync --locked
uv run --frozen ruff check .
uv run --frozen ruff format --check .
uv run --frozen mypy app scripts
uv run --frozen pip-audit --local --progress-spinner off
DOMESLY_LOAD_SECONDS=180 scripts/check.sh
```

The verification command uses disposable volumes, runs the automatic suite and exercises the restart paths. It retains the combined statement coverage data for `uv run --frozen coverage report`. The [agent guide](AGENT.md#verify-with-ollama) describes the real-model setup and smoke command.
