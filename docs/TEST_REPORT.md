# Domesly 1.2 verification

The test environment used ARM64 macOS, Docker Engine 29.1.3, Docker Compose 5.0.0, PostgreSQL 17.12 and MCP Python SDK 1.30.0. Client and server negotiated MCP protocol `2025-11-25`.

| Check | Observed result |
|---|---|
| Fresh Compose suite | **190 passed**, including 155 isolated tests and 35 integration tests. |
| Coverage | **95.90%** combined statement coverage. The suite exercised 1,636 of 1,706 application statements. |
| Restart and writer outage | The agent recovered its conversation after restart. MCP and PostgreSQL readiness returned 503 during their respective outages and 200 after recovery. During an isolated writer outage, a calendar read returned 200 and a write returned 503 and left no booking. |
| MCP connection reuse | A live-adapter integration test measured one initialization for discovery and both read tools in a booking turn. A separate case dropped the response after a real MCP booking committed, verified a new connection reconciled the result and asserted that the booking tool ran once. |
| Agent language and identifier handling | Regression tests cover call and meeting phrasings, custom titles, AM/PM clarification and uppercase UUIDs. |
| Live model | Two real Qwen 3.5 4B workflows completed through Ollama 0.40.22. Both proposed and confirmed bookings and checked attendance. The second also confirmed cancellation through the agent. REST verified stored titles, time windows, rosters and changes. |
| Model readiness | The test covers demo, a listed model, missing credentials, an invalid token, a disconnected provider and a missing model. The disposable Ollama-backed agent reached readiness and completed both smoke scenarios. |
| Sustained contention | **1,980 public requests in 180.0 seconds**. Every one of 360 contested slots produced one booking and one conflict, followed by replay, readback and cancellation. All 90 demo-agent calendar workflows returned the expected result. No unexpected failures. Local p95 full-workflow latency was 325 ms for REST and 381 ms for the agent. |
| Static and dependency checks | Ruff lint and formatting, mypy and uv lock passed. The Python package audit reported no known vulnerabilities at the time of the run. |

## Reproduce

```sh
uv sync --locked
uv run --frozen ruff check .
uv run --frozen ruff format --check .
uv run --frozen mypy app scripts
uv run --frozen pip-audit --local --progress-spinner off
DOMESLY_LOAD_SECONDS=180 scripts/check.sh
```

The check uses disposable volumes. It retains combined statement coverage in `.coverage`. The [agent guide](AGENT.md#verify-with-ollama) explains how to run `python -m scripts.live_smoke --extended` with a configured local model.

An earlier mixed run hit the harness’s 12-second agent HTTP client timeout while builds were active. The isolated repeat allowed the documented server turn budget. Its agent server logs recorded a maximum of 1,331 ms across all 90 turns. Hosted CI, hosted-model behavior and production capacity remain unverified. The workload measures local correctness and latency under contention.
