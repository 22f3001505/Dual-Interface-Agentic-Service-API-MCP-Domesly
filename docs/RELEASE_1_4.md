# Dual Interface Agentic Service (API & MCP, (Domesly)) — 1.4.0

## Upgrade and client changes

Stop the old application workers before migrating an existing stack. Keep the database and all named volumes.

```sh
docker compose stop agent api mcp
docker compose up --build -d --wait
docker compose ps
```

Alembic revision `0003` adds preview IDs and a private checkpoint for a pending MCP write. It invalidates legacy unbound previews. Ask for a new preview after upgrading. Revision `0004` makes calendar visibility checks use indexed membership without changing who can read a meeting. Startup readiness expects revision `0004`.

- **Agent clients** must echo the preview’s `proposal_id` alongside “yes” or “no”. Missing or stale bindings on pending decisions return HTTP 409. Retry a submitted decision with the original message, ID and idempotency key. The [demo](../scripts/demo.py) and [live smoke](../scripts/live_smoke.py) implement the updated contract.
- **REST and MCP clients** receive a nullable `next_cursor` on calendar pages. Pass its value back as `cursor` with the same filters. Offset pagination remains available. Unchanged moves return 409 `invalid_state` without changing the version. Unknown REST query fields return 422. Routing errors use the documented envelope.
- **Operators** should allow the 100-second Compose stop grace period. Readiness now includes database capabilities. A grant failure can cause 503 on readiness while some reads remain available. The agent sweeps expired conversations at startup and hourly.

## Review findings addressed

| Priority | Finding | Evidence |
|---|---|---|
| P0 | A replayed preview could redirect approval to a newer meeting | [Two previews, concurrent replies, decline and replay](../tests/test_recovery.py) |
| P0 | A substring could invite or remove a different person | [Real directory regression](../tests/test_recovery.py) and [scripted planner decisions](../tests/test_runtime.py) |
| P0 | A partial availability request could be reported as a group result | [Busy guest through real MCP and PostgreSQL](../tests/test_live_contract.py) |
| P0 | A completed log entry could outlive a failed reply transaction | [Atomic finalization](../app/agent/memory.py), [read-only reconciliation](../app/agent/recovery.py) and [lease fencing](../tests/lease_scenario.py) |
| P1 | Readiness passed after required grants disappeared | [Capability probes](../app/capabilities.py) and [grant changes on an isolated database](../tests/test_recovery.py) |
| P1 | Drafts lost the original time, target or guest | [Validated state](../app/agent/state.py), [shared intent parsing](../app/agent/intent.py) and [follow-up tests](../tests/test_runtime.py) |
| P1 | Unchanged moves, loose query handling and expensive late pages | [REST](../tests/test_rest.py), [MCP](../tests/test_mcp.py) and [calendar benchmark](../scripts/calendar_benchmark.py) |
| P1 | A model could substitute another time or action for a move | [Move, cancellation and target regressions](../tests/test_runtime.py) |
| P2 | A name reply lost the member edit and an eleventh meeting was unreachable in chat | [Multi-page navigation](../tests/test_calendar_pages.py) and [real member edits and calendar pages](../tests/test_recovery.py) |
| P2 | Empty-calendar timing missed isolation and recovery problems | [Two concurrent calendars](../scripts/load_check.py), [restart workloads](../scripts/recovery.py) and [aggregate database checks](../scripts/calendar_benchmark.py) |
| P2 | Transport loss could escape as a cancelled HTTP request | [SDK and external cancellation tests](../tests/test_agent_transport.py) |
| P2 | An exclusion race caused a deadlock even with the expected HTTP outcomes | [Ordered reservation locking](../app/repository.py) and [deadlock classification](../tests/test_domain_quality.py) |

See the [verification report](TEST_REPORT.md) for measured performance, test counts, failures during development and remaining limitations.
