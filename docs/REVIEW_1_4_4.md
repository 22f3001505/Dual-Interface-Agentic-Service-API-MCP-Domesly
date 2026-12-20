# Dual Interface Agentic Service (API & MCP, (Domesly)) — 1.4.4 engineering review

This review covers the [local assessment](REQUIREMENTS_MATRIX.md) at implementation commit `1f838e9`. It compares the code with `5f2bc6a`, using disposable Docker Compose projects and synthetic calendars on one ARM64 Mac. The normal development stack was left running.

## Findings and corrections

| Severity | Failure or limitation | Fix and regression evidence |
|---|---|---|
| P1 | Show A, ask to cancel B, decline, then say “Move it to 11 AM.” Demo mode could move A without confirmation. | The [runtime](../app/agent/runtime.py) selects B without inheriting A’s version. [Four regressions](../tests/test_runtime_cancellation.py) check decline and supersession, including saved previews from previous releases. The next edit requires a fresh version check and preview. |
| P2 | A timeout after a committed change could erase the result and report an unknown outcome. A lost acknowledgement while planning could also cause the terminal event to reuse a step number. | [Finalization](../app/agent/memory.py) rereads durable progress under the same row lock on exceptional exit. The [database scenario](../tests/lease_scenario.py) simulates lost acknowledgements after both planning and commit. |
| P2 | Abandoned turns with enough local evidence waited for a new message. Invalid receipts could repeatedly occupy recovery batches. | An [indexed recovery pass](../migrations/versions/0007_recover_turns.py) restores verified replies and closes interrupted planning. A mismatched receipt leaves valid staged intent for authenticated reconciliation. [Integration checks](../tests/test_recovery.py) deny finalization, restore permissions and check exactly one scheduling commit with and without a receipt. |
| P2 | The live planner could omit an unknown guest at a comma or invent a new title after a directory lookup. | [Invitation checks](../app/agent/intent.py) account for conjunctions, punctuation and following title clauses. The [shared booking policy](../app/agent/policy.py) binds quoted titles across planning paths. [Tests](../tests/test_explicit_window.py) exercise the exact prompts, omitted names, retries after clarification and checked rosters. |
| P2 | A successful scheduling read could return private data even after both audit destinations failed. | [Scheduling](../app/scheduling.py) now requires a database or queue acknowledgement before releasing the data. The [storage tests](../tests/test_domain.py) exercise a disabled, unavailable or full queue. Rejections keep their original errors. |
| P2 | “Tomorrow at 3:30” could submit a demo booking for 03:30 without asking for AM or PM. | [Clock parsing](../app/agent/intent.py) asks for the period and preserves minutes, dates and duration. Tests cover [clock-first bookings](../tests/test_runtime_booking.py) and [moves across time zones](../tests/test_runtime_moves.py). Explicit `03:30` remains a 24-hour time. |
| P2 | In a repeat capacity run, five successful REST calls used the local fallback under pressure. | [Per-actor admission](../app/auth.py) now queues same-row updates before acquiring a database connection. [Timeouts](../app/quota.py) return 503 before dispatch. [Tests](../tests/test_quota.py) check that handlers can still overlap, different actors proceed independently and delayed admissions cannot use local credit. |
| P2 | A meeting with more than 100 changes had no route to the earlier versions. | REST and MCP share an [exclusive version boundary](INTERFACES.md#page-through-appointment-history). [Cross-interface tests](../tests/test_mcp.py) check that a concurrent new change leaves subsequent pages intact and that every page checks access. |

The live adapter now separates [turn state](../app/agent/turn.py), [prompt construction](../app/agent/prompts.py) and [provider HTTP](../app/agent/providers.py). Direct interval bookings offer two choices to the model. The runtime still resolves guests, checks availability through MCP and requires explicit approval. The runtime tests are split by workflow and share [fixtures and doubles](../tests/runtime_support.py).

## Verification

- The full disposable stack passed **578 tests** in 89.41 seconds. Combined coverage was **96.93%** of 3,060 application statements. The run included real PostgreSQL, REST, MCP and agent traffic. Model responses in the automated contract test were simulated.
- The restart demo finished with the appointment cancelled at version 4. Writer downtime preserved the directory read and returned 503 for a write. Deferred read, rejection and failure audits survived API container replacement.
- MCP regained readiness in 6.24 seconds and PostgreSQL in 1.44 seconds. Ten consecutive replay, readback and conversation checks passed after each restart. Retrying the original operation and cancelling it produced one commit each.
- The lockfile check, dependency consistency check, Ruff lint and format checks, strict mypy on 44 source files and Compose configuration validation passed. The local dependency audit reported no known findings at scan time.

## Real model

[Two live workflows](../scripts/live_smoke.py) ran through local Ollama with Qwen 3.5 4B, one inference slot, an 8,192-token context and a 256-token completion limit. Each used model tool selection, MCP directory and availability reads, a bound confirmation, an attendee lookup and REST verification. The second workflow also cancelled the meeting through the agent. The cancellation preview and confirmation took 166 and 179 ms on the final code.

| Implementation | Rahul preview | Priya preview |
|---|---:|---:|
| `8856aaf`, first run | 9.797 s | 9.088 s |
| `8856aaf`, second run | 8.812 s | 9.278 s |
| `a9154ff` | 9.573 s | 9.046 s |
| `1f838e9`, alongside the full suite | 13.028 s | 10.721 s |

These are individual server-recorded turn durations. Both final previews finished sooner than in the [1.4.3 run](REVIEW_1_4_3.md), but hardware load and model timing vary. The measurements do not predict latency with simultaneous users or a hosted model.

## Cross-replica correctness

Revision `1f838e9` ran with two replicas of each adapter. The 60-second test launched four contested bookings and one two-turn demo conversation per second. Every one of the 240 contested slots had a single winner. The 1,380 public requests yielded no unexpected failures. Independent MCP sessions racing the same operation returned one booking, with one commit and one replay. The two agent replicas enforced a combined 60-request rolling limit.

| Measurement | Result |
|---|---:|
| Scheduling commits, replays and expected conflicts | 480, 240, 240 |
| Reads, completed turns and unfinished turns | 360, 120, 0 |
| Deadlocks and idle transactions | 0, 0 |
| REST request p95 and workflow p95 | 46.5 ms and 93.3 ms |
| Agent request p95 and workflow p95 | 68.2 ms and 151.2 ms |
| Sum of service CPU means | 37.17% of one core |

The same workload on `a9154ff` overlapped with other containers starting or shutting down. Under that contention, p95 reached 783.0 ms per REST workflow and 1,092.8 ms per agent workflow. Host conditions differed, so these figures cannot isolate the cost of the admission change.

## Replica capacity

On `1f838e9`, the [capacity test](../scripts/capacity_check.py) ran two replicas per adapter, alternating requests across the REST processes. Each stage used independent booking windows and existing private appointment reads. Results include response validation. The generator starts the next request as soon as a worker finishes. The burst sends a single request per worker.

| Concurrent clients | Requests | Successful requests/s | Booking p95 | Read p95 |
|---:|---:|---:|---:|---:|
| 4 | 512 | 165.55 | 40.2 ms | 32.5 ms |
| 16 | 512 | 228.26 | 119.4 ms | 107.3 ms |
| 32 | 512 | 228.22 | 249.3 ms | 232.6 ms |
| 64 | 512 | 159.81 | 851.6 ms | 985.3 ms |
| 128 burst | 128 | 128.83 | 911.8 ms | 854.3 ms |

All 2,176 measured requests succeeded. Including four fixtures, the database held 548 commits, 1,632 read events and 2,180 distinct audit records. The test detected no deadlocks, idle transactions or local quota fallback. A separate burst of 80 agent reads followed one conversation creation under the same identity. The shared limit allowed 59 reads and rejected 21 with HTTP 429.

Across 46 samples, the REST processes averaged 74.34% and 75.40% CPU and peaked at 76.9 and 83.3 MiB. PostgreSQL averaged 53.77% CPU with a peak of 102.7 MiB. Host inference is excluded. Doubling concurrency from 16 to 32 yielded essentially the same throughput at more than twice the p95 read latency. At 64 clients, read p99 reached 1,475.8 ms. This short single-host test cannot establish a sustained service level.

An earlier run on `8856aaf` passed with no fallback. Repeating it on `a9154ff` returned successful HTTP statuses, but the benchmark failed because five API admissions were checked only locally. The counts and thresholds stayed the same for the rerun after the admission fix. These trials have different host loads. They demonstrate the admission behavior under test, without establishing a general speedup.

## History at the page boundary

On `a9154ff`, the [history benchmark](../scripts/history_check.py) seeded 100,000 read events for one appointment with one committed change. After five warmups, 30 HTTP reads had a median of 8.5 ms, p95 of 20.4 ms and maximum of 47.8 ms. After timing, 101 reschedules produced 102 versions. The first page returned versions 102 through 3. A request with `before_version=3` returned versions 2 and 1. There were no gaps or duplicate versions.

## What still limits the score

- **Architecture.** REST and MCP share scheduling transactions and constraints. The scheduler and agent still commit separately. If a worker dies after a write leaves the process but before a usable receipt exists, the operation can stay unresolved until the same actor sends a message. The service never replays that write on its own.
- **Correctness.** The closed directory and English grammar have explicit boundaries. A model can misunderstand free-form phrasing. Live writes require review of the actual title, meeting, guests and interval. The two live scenarios cover a small sample of model behavior.
- **Maintenance.** Time parsing, permission to act and draft restoration span several modules. The fixes in this release illustrate the cost of testing their interaction. Statement coverage cannot establish that every sequence of two or three turns targets the correct meeting.
- **Efficiency.** One verified read can involve a quota transaction, a calendar read and an audit transaction. More callers increased tail latency sharply. The agent burst measured admission for conversation reads. It gives no estimate of concurrent model capacity.
- **Operations.** The audit queue is finite and shares the host failure domain. Admission timeouts return 503. Other PostgreSQL admission failures temporarily leave each process enforcing its own local limit. Hosted CI, multi-host failover, encrypted public ingress and longer saturation tests remain unverified.

## Upgrade

Keep your original Compose project name in `.env` before running any commands. If the installation used the previous default, set `COMPOSE_PROJECT_NAME=domesly`. This lets Docker find the existing volumes after the repository rename.

Version 1.4.4 expects schema `0007`. Back up the database and preserve the database, credential and audit volumes. Pick a quiet window, let active messages finish, then run the following from the new checkout.

```sh
docker compose stop agent api mcp
docker compose up --build -d --wait
docker compose ps
```

The migration adds a nullable private receipt and a partial index for active leases. All three adapters verify the schema revision. Downgrading drops the receipt column, so reconcile in-flight work before any rollback.

A disposable 1.4.3 installation created a booking on revision `0006`. After upgrading, replaying its original key and payload returned the same appointment. A downgrade and re-upgrade preserved one appointment, one operation result and one committed audit. The new index existed only at `0007`. The rehearsal used the migration in `8856aaf`. It was unchanged in the final follow-up.

## Reproduce

Use Python 3.13, Docker and Compose 2.24.4 or later. The measurements used Python 3.13.5 and Docker Desktop with 10 virtual CPUs and about 7.7 GiB of Docker memory. Run benchmark commands separately to limit competition for host resources.

```sh
uv sync --locked
uv lock --check
uv pip check
uv run --frozen ruff check .
uv run --frozen ruff format --check .
uv run --frozen mypy --strict app scripts
uv run --frozen pip-audit --local --progress-spinner off
scripts/check.sh
scripts/check.sh --benchmark-history
scripts/check.sh --benchmark-capacity
DOMESLY_LOAD_SECONDS=60 scripts/check.sh --benchmark-replicas
```

For the optional model trial, follow the [Ollama setup](AGENT.md#verify-with-ollama) and run `uv run --frozen python -m scripts.live_smoke --extended`. The default Compose setup uses the offline planner. See the [earlier release](REVIEW_1_4_3.md) for the previous measurements.
