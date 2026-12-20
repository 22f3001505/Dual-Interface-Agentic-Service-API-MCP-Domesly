# Dual Interface Agentic Service (API & MCP, (Domesly)) — 1.4.3 engineering review

The baseline was `a6b9b68`. This review covers the local assignment and uses disposable PostgreSQL and Docker Compose projects on an ARM64 Mac. Tests used synthetic appointments. Hosted CI and hosted models were outside this run.

## Correctness findings

| Priority | Reproduction | Correction and evidence |
|---|---|---|
| P2 | A day after an unresolved guest name, replying “Rahul” could automatically book a meeting in demo mode. A late clock answer could do the same. | [Scheduling drafts](../app/agent/intent.py) expire after five minutes, including across repeated questions. Old drafts without deadlines cannot authorize a booking. [Tests](../tests/test_runtime.py) check the exact boundary, a day later and a prompt spanning midnight. |
| P2 | A mistaken model could propose a booking for “Am I free at 10 AM tomorrow?” or a move for “Cancel” followed by a meeting UUID. Both proposals still required approval. | The [planner policy](../app/agent/policy.py) restricts known availability requests to reads independently of date parsing. An explicit cancellation binds the action and target. Tests include “Do I have any free time tomorrow at 10 AM?” and “Could we meet tomorrow at 10 AM?” |
| P2 | An intermediate meeting read could replace the displayed version before the model proposed a member edit or cancellation. | The runtime rejects stale internal reads. A deliberate inspection can refresh the selection. |
| P2 | During a writer outage, a completed read or rejection could lose its audit record. | Each service can persist metadata to a bounded [SQLite queue](../app/audit_queue.py). Replays use the original event ID. The [outage check](../scripts/recovery.py) replaces the API container before reenabling writer logins. |
| P2 | Four scheduler processes could request 32 connections per PostgreSQL login against a maximum of 24. Independent process quotas could multiply the advertised limit. | The [scheduler pools](../app/db.py) now permit five connections each. Two replicas of each adapter can open 20 reader, 20 writer and 16 agent connections in total. A [rolling budget](../app/quota.py) coordinates healthy replicas. Each process tracks its own admissions for temporary use if the shared check fails. |
| P2 | A crashed agent could retain ownership for 90 seconds. | The [lease](../app/agent/memory.py) now expires after 15 seconds, with renewals every five seconds during work. A subsequent message can recover an expired turn. The [database scenario](../tests/lease_scenario.py) shortens timers to exercise renewal and takeover. It checks that a stale worker cannot append or finish. |
| Minor | The model adapter could append an interval instruction after allocating its serialized message budget. | Instructions are included before selecting history. The [boundary test](../tests/test_explicit_window.py) fills the 24,000-character allowance. |

The [operator retention procedure](SECURITY.md#operator-retention) is opt-in. The CLI supports a read-only preview and a single bounded apply pass. It removes old audit rows and clears expired response snapshots while reserving operation keys. The [integration test](../tests/test_retention.py) checks history, matching replay, conflicting reuse, status lookup and preservation of a cancelled appointment through both interfaces. The command was only applied to synthetic test data.

## Verification

The source at `b709ca0` passed **536 tests** in 65.60 seconds, comprising 475 offline and 61 integration cases. Application statement coverage was **97.33%** with 2,844 of 2,922 statements executed across the host and services. The threshold remained 95%. Ruff, formatting, strict mypy across 41 application and script files, lock consistency and package compatibility passed. A local pip-audit check reported no known vulnerabilities at the time of the run.

The restart walkthrough confirmed the cancellation at version 4 via REST. With writer logins disabled, the directory read returned 200, a missing appointment returned 404 and a write returned 503. The read, rejection and failure audit entries survived API replacement. MCP restored readiness in 15.62 seconds and PostgreSQL in 10.45 seconds with other work on the host. Ten consecutive replay, readback and agent checks succeeded after each recovery. The writer retry and cancellation each persisted once.

An early run exposed a duplicate ID in the malformed-record test fixture. A later run caught two mocked model tests sending guest IDs and timestamps after a complete verified group check. The tests now enforce the smaller schema and assert the exact stored time and roster, including recovery from a lost commit response. One retention test also lost its idle HTTP connection between separate operator jobs. It now uses fresh connections to check committed state.

## Live model

The [extended smoke test](../scripts/live_smoke.py) used local Ollama and Qwen 3.5 4B, 8,192 context tokens, one inference slot and a 256-token completion limit. Each scenario verifies that the model uses MCP before approval, checks the committed title, time and attendees over REST, then asks for the roster in the same chat. The second scenario also previews and confirms cancellation and checks the result through REST.

Early trials exposed unnecessary participant clarification, an HTTP 409 during a planning turn and a proposal that failed validation. None established an unapproved booking. The provider can now request multiple names in one decision. The runtime resolves them individually via MCP. It binds [explicit ISO ranges](../app/agent/windows.py) and lets the model supply only the title after a complete successful group check. Known roster reads use MCP directly.

| Run | Rahul booking preview | Priya booking preview | Roster reads | Agent cancellation preview |
|---|---:|---:|---:|---:|
| [1.4.2](REVIEW_1_4_2.md) | 47.983 s | 42.541 s | 12.955 s and 8.624 s | 11.140 s |
| First run with bound ISO ranges | 24.126 s | 12.529 s | 114 ms and 65 ms | 12.799 s |
| Repeat with bound ISO ranges | 10.926 s | 12.065 s | 127 ms and 141 ms | 8.057 s |
| Final source during Compose tests | 24.929 s | 34.843 s | 132 ms and 214 ms | 15.054 s |

Durations are server-recorded agent turns. The two intermediate runs preceded the last additions to availability phrasing and prompt budgeting. The data is a small sample from one model, with other work on the host. It gives no reliable success rate across free-form requests or inference hardware.

## Replica measurements

The [replica harness](../scripts/replica_check.py) uses two independent processes for each of REST, MCP and the demo agent, with shared PostgreSQL. It starts with 10,000 historical meetings. A preflight sends the same operation key to both MCP instances and verifies one commit and one replay. The timed workload starts four two-client booking races and one two-turn conversation every second. Clients switch replicas for replay and conversation continuation. The generator caps outstanding workflows and fails on excess backlog.

| Measurement | First run, 180 s | Smaller pools under competing load, 180 s | Final repeat, 60 s |
|---|---:|---:|---:|
| Contested slots | 720 | 720 | 240 |
| Two-turn chats | 180 | 180 | 60 |
| Public requests | 4140 | 4140 | 1380 |
| Peak client requests in flight | 9 | 14 | 9 |
| REST requests p95 | 53.9 ms | 109.3 ms | 51.7 ms |
| REST requests p99 | 89.6 ms | 221.6 ms | 74.7 ms |
| Agent requests p95 | 79.2 ms | 172.1 ms | 71.7 ms |
| Agent requests p99 | 111.8 ms | 281.5 ms | 94.8 ms |
| REST workflows p95 | 127.8 ms | 314.0 ms | 111.1 ms |
| REST workflows p99 | 216.6 ms | 634.8 ms | 159.1 ms |
| Agent workflows p95 | 185.1 ms | 425.2 ms | 161.6 ms |
| Agent workflows p99 | 345.0 ms | 816.0 ms | 199.9 ms |
| Combined container CPU mean | 38.54% | 58.62% | 38.03% |
| Maximum sampled application memory | 111.2 MiB | 111.4 MiB | 108.0 MiB |

The first run preceded the connection cap change. The second used the smaller pools and overlapped with other test stacks, an upgrade rehearsal and Docker builds. It preceded the final question recognition and model budgeting edits. The final repeat ran after these tests exited. Different host contention and run lengths prevent attributing differences solely to connection pool settings. CPU measurements sum Docker container means as a percentage of one logical CPU. Memory values are sampled maxima. Host-side model inference is excluded.

Each 180-second run recorded 1,440 committed changes, 720 replays, 720 expected conflicts, 1,080 reads and 360 completed turns. The final 60-second run recorded 480 committed changes, 240 replays, 240 expected conflicts, 360 reads and 120 completed turns. Every contested slot had exactly one winner in all three runs. The database checks found no deadlocks, unfinished turns, idle transactions or retries. A separate post-run check starts fresh agent budgets in the disposable database, alternates 60 invalid-path requests across both replicas and verifies HTTP 429 on each replica for requests 61 and 62.

## Remaining risks

- The demo language is constrained. A live model can still misunderstand a request, request clarification or exceed the turn deadline. Always review the preview before confirming.
- Lease expiry enables recovery on the next message. A process pause can still interrupt a turn. A lost mutation acknowledgement requires reconciliation and can produce an unknown outcome.
- A local audit volume has finite capacity and shares the host failure domain. A full queue, simultaneous storage failure or crash before durable insertion can lose a read audit. The mutation audit stays in the scheduling transaction.
- Quota admission adds a database transaction and can become a point of contention. During storage failure the per-process fallback weakens the aggregate limit.
- This workload checks local consistency and latency. It cannot establish peak throughput, multi-host behavior or long-term memory stability. Business data retention requires an operator policy and independent backups.

## Upgrade

Plan a quiet window. Preserve the database, credential and audit volumes. Schema revision `0006` creates shared request budgets and two retention indexes. Building indexes can block writes. Older application binaries check for their own schema revision. Stop them before migration and upgrade all three services together.

```sh
docker compose stop agent api mcp
docker compose up --build -d --wait
docker compose ps
```

An isolated upgrade rehearsal created an appointment through the 1.4.2 REST API on schema 0005. After upgrading, the same key and payload returned the identical snapshot. Downgrade to 0005 and re-upgrade to 0006 retained the appointment, one operation snapshot and its committed audit. Both new retention indexes were present only at 0006. Downgrade drops request budgets. A downgrade cannot restore snapshots or history already deleted by the operator.

## Reproduce

Run the following from a fresh checkout with Docker and Python 3.13. The replica override requires Compose 2.24.4 or later. Run measurements separately for comparable timings.

```sh
uv sync --locked
uv lock --check
uv pip check
uv run --frozen ruff check .
uv run --frozen ruff format --check .
uv run --frozen mypy --strict app scripts
uv run --frozen pip-audit --local --progress-spinner off
scripts/check.sh
DOMESLY_LOAD_SECONDS=180 scripts/check.sh --benchmark-replicas
```

Use the [Ollama instructions](AGENT.md#verify-with-ollama) to run the optional real-model scenarios. See [the requirements matrix](REQUIREMENTS_MATRIX.md) for implementation and test links.
