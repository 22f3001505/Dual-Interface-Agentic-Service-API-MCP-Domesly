# Dual Interface Agentic Service (API & MCP, (Domesly)) — 1.3.0

This is a historical release. Its original test report is available in Git at `v1.3.0:docs/TEST_REPORT.md`. See the [1.4 changes](RELEASE_1_4.md) for subsequent corrections.

| Finding | Change | Evidence |
|---|---|---|
| REST accepted conflicting or misplaced cancellation preconditions | Reject repeated keys, duplicate JSON names, unknown edit options, non-integer versions and populated bodies on bodyless operations. | [Request checks](../tests/test_boundary.py) and [cancellation replay](../tests/test_rest.py) |
| The HTTP factory pulled the planner and MCP SDK into the REST process | Inject readiness checks. Overlap independent probes and enforce an overall deadline. | [Process and version checks](../tests/test_interfaces.py) and [readiness checks](../tests/test_boundary.py) |
| Each discovery generated the same 13 JSON Schema contracts | Precompute the catalog and validators at startup. Copy the catalog on discovery and validate each result before returning it. | [Protocol tests](../tests/test_mcp.py) |
| A history request fetched all member details just to authorize the reader | Select the visible version and fetch the requested events. Keep calendar pages to at most two data queries. | [Bounded SQL and concurrent edit tests](../tests/test_domain_quality.py) |
| Clock changes could produce a misleading preview or history | Compare absolute instants through UTC, show the offset at repeated hours, and record verified local timestamps. | [Time and transition tests](../tests/test_runtime.py) |
| An unquoted title could absorb a guest clause. A time clarification could lose the meeting. | Separate booking, draft and move handling. Keep a five-minute move draft tied to the verified version. | [Conversation tests](../tests/test_conversations.py) |
| A planner could omit a resolved guest or replace the roster with a single user search | Restrict guest choices, correct an omission once, verify exact availability, and render a roster directly from the verified member list. | [Planner tests](../tests/test_runtime.py) and [real model smoke](../scripts/live_smoke.py) |
| Live planning created one HTTP client per call and buffered arbitrary responses | Reuse one model client per turn and cap each uncompressed reply at 1 MiB. | [Bounded responses](../tests/test_provider_limits.py) and [client reuse](../tests/test_live_contract.py) |
| The old workload reported only p95 workflow latency | Run uninstrumented release images separately, record request and workflow distributions, concurrency, throughput, CPU and memory. | [Load harness](../scripts/load_check.py) and [measurement tests](../tests/test_load_metrics.py) |

## Upgrade

Run `docker compose up --build -d --wait` from the updated source. This release keeps Alembic revision `0002` and the same HTTP routes, MCP tool names and volume layout. Retain all named volumes. Clients should send a single decimal `expected_version` query parameter for an existing appointment and use a fresh idempotency key for each distinct change. Providers must accept identity encoding and keep model replies and catalog responses within the documented size bound.
