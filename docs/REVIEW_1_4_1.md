# Dual Interface Agentic Service (API & MCP, (Domesly)) — 1.4.1 candidate review

The final application and test files match local commit `7047b3d`. The comparison uses `v1.4.0` at `a373835`. All results below come from local runs on ARM64 macOS with Docker Desktop. No hosted CI run was verified.

## What broke in 1.4.0

The [previous release](TEST_REPORT.md) passed all 360 tests again in a fresh Compose project. The additional checks below still exposed user-visible errors. The tests use synthetic accounts and isolated databases.

| Area | Before | Change and verification |
|---|---|---|
| A booking waits for a calendar lock | A request started 650 ms before its slot. The audit timestamp was already 719 ms past the start when the scheduler accepted it. REST returned 201 and an immediate cancellation returned 409. | [Recheck the deadline](../app/scheduling.py) after the final awaited write, inside the transaction. Repeating the PostgreSQL lock test returned 422 with no saved appointment or operation and just a rejection audit. [Controlled-clock tests](../tests/test_domain_quality.py) cover six mutations, both times on a move and replay after start. |
| Guests disappear into a title | Three prompts including “titled Roadmap with: Rahul, Priya” created solo appointments in demo mode. | All three now request clarification without a write. A quoted title plus a separate guest still works. [Parser rules](AGENT.md) explain when to quote titles. |
| A guest correction loses the request | After “Rahul and Bob”, replying “Priya” lost the request. | Replace one unresolved name and look up the full set again. A real roster read returned Alice, Rahul and Priya. Two unknown names require a clearer instruction. |
| Dated moves cross timezones | A calendar date in chat could be interpreted in the meeting timezone. | A Kolkata request for 11 AM on May 7, 2033 produced 10:30 PM on May 6 in Los Angeles and preserved 45 minutes. A clock alone uses the original meeting day and zone. A 1.4.0 draft lacking date provenance asks again before moving. |
| History leaves stale focus | After inspecting B’s history, “Cancel it” could preview A. Confirmation was still required. | The authorized history lookup sets focus to B and includes its ID in the answer. [Scripted planner tests](../tests/test_runtime.py) cover the preview and the draft cases above. |
| The model times out before a write | A read-only planning timeout told the caller to check an operation that had never been sent. | The [message handler](../app/agent/main.py) records a planning timeout before the write checkpoint. [Timeout tests](../tests/test_turn_failures.py) retain the unknown outcome and lookup ID once a change might have been sent. |
| Large MCP results occupy the event loop | Each response walked a JSON Schema in Python before returning two encodings. | [MCP](../app/mcp_server.py) validates against the shared output model and serializes canonical values. [Contract tests](../tests/test_interfaces.py) exercise the published schema, invalid envelopes, inconsistent rosters and matching text and structured results. |

The scheduler checks the clock at its last opportunity to roll back. The final database commit and network delivery can still finish later. A confirmed replay returns the original result even after its slot has passed.

## Verification

| Check | Result |
|---|---|
| Fresh isolated Compose suite | **398 passed**, including 343 isolated tests and 55 integration tests against PostgreSQL, REST, MCP and the agent. |
| Application statement coverage | **96.97%**, 2,397 of 2,472 statements. The gate stayed at 95%. |
| Static checks | Ruff lint and format, strict mypy across the 32 application and script files, lockfile verification and Compose configuration passed. `uv pip check` reported compatible installed dependencies. |
| Agent restart | The roster survived restart and REST verified cancellation at version 4. |
| Dependency recovery | MCP regained readiness in 6.13 s and PostgreSQL in 1.37 s. Ten consecutive replay, readback and MCP conversation checks passed after each restart. A writer outage allowed directory reads and returned 503 on mutation. The same-key retry and cancellation each persisted exactly once. |
| Split requests and recovery | The [conversation tests](../tests/test_conversations.py) check date and time supplied in separate turns, no early write, and both legacy and new recovery states. The [lease test](../tests/lease_scenario.py) verifies a checkpoint is persisted before the original worker loses ownership. |

## Live model

Two exploratory runs on the default Ollama server used a 65,536-token context. The first asked for a name before trying the directory. The next timed out after an availability check and returned an unknown operation. PostgreSQL showed zero writes. The planner instruction now explicitly accepts a first name for lookup while retaining exact-match checks. Pre-write timeouts, cancellations and abandoned turns now have a distinct reply. Older in-progress turns without a checkpoint still require verification.

A separate local Ollama process ran Qwen 3.5 4B with 8,192 context tokens, one parallel request, reasoning effort set to none and a 256-token output budget. Both extended smoke scenarios passed. Each booking required an exact directory read, availability, explicit approval and a separate REST check of title, times and participants. REST cleaned up the first booking. The second used the agent to request and confirm cancellation. Both ended cancelled.

The table uses persisted turn durations from the final application commit.

| Turn | Rahul | Priya |
|---|---:|---:|
| Preview | 47.667 s | 41.829 s |
| Approval and booking | 478 ms | 410 ms |
| Roster recall | 12.433 s | 8.625 s |
| Cancellation preview | via REST | 13.167 s |
| Confirm cancellation | via REST | 82 ms |

The same two scenarios also passed before the final split-date and recovery changes, with previews taking 44.639 s and 43.023 s. The successful runs changed both the prompt and the model context from the exploratory runs. They cannot identify which change helped. Four successful previews of two requests within a 60-second deadline provide little evidence of general model reliability.

## Performance

### Final build against a fresh 1.4.0 run

Both versions ran for 30 seconds on the same host in succession, candidate first, without coverage tracing. Each handled 390 public requests at 13 requests/s, with up to ten in flight. Both finished 30 two-turn demo reads, resolved all 60 booking races with one winner each, and recorded zero deadlocks, retries, unfinished turns or unexpected failures. The database held 10,000 historical meetings.

| Measurement | 1.4.0 rerun | 1.4.1 candidate |
|---|---:|---:|
| REST workflow p95 | 115.7 ms | 138.1 ms |
| Demo agent workflow p95 | 190.8 ms | 217.1 ms |
| REST request p95 | 64.3 ms | 78.6 ms |
| Agent request p95 | 74.4 ms | 101.9 ms |
| Median REST cursor page | 17.4 ms | 22.9 ms |
| Median MCP cursor page | 50.2 ms | 47.5 ms |
| Sum of mean container CPU, one core = 100% | 20.04% | 21.35% |
| Largest observed container memory | 109.1 MiB | 97.0 MiB |

The candidate had slower workflow tails in this pair. The MCP page median improved slightly. One run per version cannot establish causality, a memory trend or a throughput ceiling. REST workflows include competing bookings, replay and cancellation. Agent workflows create a conversation, read a calendar and check the roster. They use the offline planner.

### Earlier 60-second candidate run

The 60-second benchmark used a fresh Compose project with coverage disabled. It exercised demo reads and REST writes after the legacy draft fix and before the last changes to prompts, checkpoint handling and date-only follow-ups.

| Measurement | Observed |
|---|---|
| Mixed load | 780 public requests, 13.0 requests/s, peak 10 in flight. All 120 contested slots had exactly one winner. All 60 two-turn demo workflows completed. |
| PostgreSQL outcomes | 240 commits, 120 replays, 120 conflicts, 240 reads and 120 completed agent turns. Zero deadlocks, retries, unfinished turns or idle transactions at the final check. |
| Workflow p50 / p95 / p99 | REST 90.1 / 114.2 / 142.8 ms. Demo agent 127.9 / 176.3 / 205.4 ms. |
| Individual request p95 | REST 67.1 ms across 600 requests. Demo agent 79.2 ms across 180 requests. |
| Calendar pages | With 10,000 appointments and 100 results per page, median REST offset 9,700 was 26.4 ms. The equivalent REST cursor took 14.1 ms and the MCP cursor 34.2 ms. Each used 12 warm samples. |
| Containers | 234 samples per service. The four CPU means summed to 19.74% of one core. Peak measured memory was 74.4 MiB for REST, 86.5 MiB for MCP, 108.4 MiB for the agent and 91.2 MiB for PostgreSQL. Agent memory started at 91.1 MiB and ended at 99.6 MiB. |

For a measure of run-to-run variation, the original [1.4.0 report](TEST_REPORT.md) recorded 98.2 ms and 165.6 ms for the two workflow p95 values. The same 1.4.0 code returned 115.7 ms and 190.8 ms in the rerun above.

An isolated CPU comparison used Python 3.13.5 on the same host with the same synthetic four-person appointments. For each build, call `app.mcp_server._response("list_appointments", result)` 65 times, exclude five warmups and take the median of the per-call differences in `time.process_time_ns()`. A 100-row page went from 11.046 ms to 1.708 ms. This measurement excludes the database, SDK transport and HTTP.

## What remains uncertain

- The [agent loop](../app/agent/runtime.py) coordinates planner output, grammar, remembered references and approval. It still depends on several dictionaries and on a fixed local directory. Phrasings beyond the documented grammar need broader evaluation.
- A committed change has a transactional audit. Reads and rejected requests use a separate writer connection. During a writer outage those events may survive only in logs. Operation snapshots and business audit records grow independently of conversation expiry. A retention policy must preserve replay and reconciliation guarantees.
- A crashed worker can leave a turn pending until another message arrives after the 90-second lease. Confirmed writes can be visible on the calendar before chat recovers.
- Four identities, paced contention and short calendar reads do not measure open-loop capacity, long-term memory growth, hosted inference or a multi-replica deployment. Docker measurements exclude the host model.

## Reproduce

Use Python 3.13 and Docker Compose. Run these checks separately with the host otherwise idle.

```sh
uv sync --locked
uv pip check
uv run --frozen ruff check .
uv run --frozen ruff format --check .
uv run --frozen mypy --strict app scripts
scripts/check.sh
DOMESLY_LOAD_SECONDS=30 scripts/check.sh --benchmark
DOMESLY_LOAD_SECONDS=60 scripts/check.sh --benchmark
```

The optional [live model walkthrough](AGENT.md#verify-with-ollama) uses a separate provider. For the manual queue test use a disposable database. Hold the organizer’s [participant-day transaction lock](../app/repository.py) in one session. In another, submit a booking 650 ms in the future and release the lock after 1.35 seconds. Inspect the response, appointment, operation and audit together. The controlled-clock tests avoid relying on host scheduling.

No database migration is required from 1.4.0. Rebuild all application services together with `docker compose up --build -d --wait`. Reuse the existing database and credential volumes.
