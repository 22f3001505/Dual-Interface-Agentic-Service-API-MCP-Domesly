# Dual Interface Agentic Service (API & MCP, (Domesly)) — 1.4.2 candidate review

Evaluation scope is the local backend assignment. The baseline was `b140ab2` and the revised implementation is `e3f869a`. Runs used synthetic accounts in separate Compose projects on the same ARM64 Mac with Python 3.13.5. No hosted CI or hosted model run was verified.

## Findings and corrections

| Priority | Reproduction | Outcome |
|---|---|---|
| P1 | List a single May 7 appointment. Another client moves it to May 15. Ask to move it to 11 AM or add Priya. The previous agent could edit May 15 silently. | [Focus](../app/agent/focus.py) carries the displayed version. The agent rejects stale edits and asks for a fresh selection. The scheduler still checks the version inside its transaction. [Regression tests](../tests/test_focus_version.py) cover both commands and a real HTTP reschedule between turns. |
| P1 | A scripted planner selected cancellation in response to “Show it”. The old agent offered a cancellation preview. Approval was still required. | Direct [inspection requests](../app/agent/intent.py) can only retrieve details or history. The runtime verifies the requested target and ends the turn on the verified read. [Planner tests](../tests/test_runtime.py) inject incorrect tool choices. |
| P2 | “Move it tomorrow” followed by “Move it to 11 AM” lost the meeting. A repeated clarification could extend the five-minute deadline. | [Move tests](../tests/test_move_resume.py) cover the date, timezone, original expiry, rescheduling across midnight and a concurrent edit. An ID-only selection requires review before a direct edit. |
| P2 | A slow model consumed part of the five minutes offered for approval. | [Persistence](../app/agent/memory.py) uses the database clock when saving a new preview. The [lease scenario](../tests/lease_scenario.py) simulates 45 seconds spent planning, checks the remaining window and verifies replay cannot renew it. |
| P2 | Live planning could stop after checking that a requested booking was available. | The runtime may offer a preview for a fully specified, recognized booking with the same verified time and exact roster. Tests check that a free-time question, unknown intent and occupied slot cannot use this path to offer a change. All live changes still require approval. |
| P2 | Every health probe could repeat a remote catalog request. | [Concurrent probes](../tests/test_catalog_readiness.py) now share one request per configuration. A positive match is cached for up to 60 seconds. Failure is retried on the next probe. A provider outage during that minute can be missed. |
| P2 | Retrieving one committed change could scan thousands of read audit records for the same appointment version. | The [new index](../migrations/versions/0005_appointment_history.py) places status between appointment ID and version. See measurements below. |

The [agent contracts](../app/agent/contracts.py) now live separately from orchestration. The normal execution and crash recovery paths use the same validation. Reconciliation never reissues a mutation.

## Checks

**Final candidate `e3f869a`** passed **449 tests** in 24.90 seconds, with 392 offline and 57 integration cases. Combined application statement coverage was **97.22%**, with 2,549 of 2,622 statements executed. The restart demo verified the cancelled appointment at version 4 through REST. During writer failure the directory read returned 200 and a write returned 503. MCP recovered readiness in 5.58 seconds and PostgreSQL in 1.34 seconds. Ten consecutive checks of replay, readback and conversation behavior passed after each restart. The retry and cancellation each persisted once.

### Earlier runs and additional checks

- The unmodified 1.4.1 suite passed all 398 tests and measured 96.97% application statement coverage. It still missed the issues above.
- The first candidate passed **443 tests**, including 386 offline and 57 integration cases. Application statement coverage was **97.20%**, or 2,537 of 2,610 statements. The threshold stayed at 95%.
- On the first run the standalone demo got HTTP 429 after the suite passed. The test traffic had consumed the same actor’s per-minute quota. The new cross-interface case uses its own organizer and the disposable agent restarts before the demo. Production limits are unchanged.
- The repeat passed the restart demo and verified cancellation at version 4 through REST. During writer failure a read returned 200 and the mutation returned 503. MCP and PostgreSQL recovered readiness in 6.13 and 1.33 seconds respectively. Ten consecutive rounds after each restart verified replay, readback and conversation behavior. The retry and cancellation each persisted once.
- Ruff lint and formatting, strict typing of application and script files, dependency compatibility, lockfile and Compose configuration were checked locally. A local pip-audit run reported no known vulnerabilities among the installed packages at the time of the check.

## History latency

The [history benchmark](../scripts/history_check.py) creates one real booking and 100,000 synthetic reads of that version. Each timed GET verifies that the response contains exactly the committed booking. The five warmup requests are excluded, leaving 30 samples per run. Times cover the public REST request and its separate audit write.

| Schema on the same database | Median | p95 | Maximum |
|---|---:|---:|---:|
| 0004 | 11.7 ms | 12.9 ms | 14.0 ms |
| 0005 | 3.8 ms | 6.7 ms | 8.7 ms |

A separate fresh Compose run of `scripts/check.sh --benchmark-history` on `e3f869a` verified all 35 responses. Its 30 timed reads had a 4.3 ms median, 5.9 ms p95 and 6.0 ms maximum. Only the paired runs above used the same data volume.

The initial upgrade retained one appointment and 100,036 audit rows. After another 35 reads, downgrade and re-upgrade both preserved the appointment and all 100,071 audit rows. The old and new indexes were checked at each revision. This exercise used the scheduling service and migration before the last changes to agent policy. It measures a single read-heavy distribution. It cannot establish a general throughput improvement.

## Mixed workload

The 30-second run at `fb409af` preceded the last live-only guest lookup change. It exercised actual REST writes and demo agent reads in an uninstrumented Compose stack. The harness sent 390 public requests at 13 requests/s, with up to ten in flight. All 60 contested slots had one winner and all 30 two-turn conversations completed. The database recorded 120 commits, 60 replays, 60 conflicts, 120 reads and 60 completed turns. The final check found zero unfinished turns, deadlocks, retries and idle transactions.

| Measurement | Median | p95 | p99 |
|---|---:|---:|---:|
| REST workflow including race, replay, lookup and cancellation | 91.9 ms | 157.5 ms | 172.9 ms |
| Agent workflow including conversation creation, calendar and roster reads | 136.7 ms | 207.1 ms | 226.9 ms |
| Individual REST requests | 15.8 ms | 69.0 ms | 94.6 ms |
| Individual agent requests | 54.5 ms | 89.4 ms | 113.3 ms |

With 10,000 four-person appointments, median page times were 29.8 ms at REST offset 9,700, 16.2 ms for a REST cursor and 42.5 ms for an MCP cursor. Each used twelve warm samples. Across 114 samples per container, mean CPU summed to 21.41% of one core. The largest observed footprint was 97.1 MiB for the agent. Agent memory rose from 91.4 to 96.9 MiB. These Docker figures exclude inference on the host.

The [previous 30-second run](REVIEW_1_4_1.md) measured REST and agent workflow p95 values of 138.1 and 217.1 ms. REST was slower this time. The agent was faster. One short run on each build cannot establish why.

## Live model

An initial attempt with Qwen 3.5 4B on local Ollama passed the first scenario. In the second the provider asked for AM or PM despite an offset-bearing ISO timestamp. No second booking was submitted. The live instruction now states how to interpret such timestamps. The adapter retained its per-call timeout and the 60-second turn deadline.

On the next attempt, the first scenario passed with a 43.730 s preview. The second returned a participant clarification before doing any directory search. The revised live runtime permits one exact directory search for an unquoted, explicitly named guest when the model asks to repeat that name before making any observation. It never supplies an ID from the local directory. The tool must verify the match. Automated checks cover unknown and partial names, a quoted title, multiple names, and a second clarification. Both early attempts ended without an unauthorized write.

The extended [live smoke run](../scripts/live_smoke.py) passed both scenarios on `e3f869a` using local Qwen 3.5 4B with an 8,192-token context and one inference slot. Each scenario verified the saved appointment via REST and used a follow-up to check the roster. The first used REST cleanup. The second requested and approved cancellation in chat, then verified the final state via REST.

| Agent turn | Rahul | Priya |
|---|---:|---:|
| Booking preview | 47.983 s | 42.541 s |
| Approval and booking | 275 ms | 206 ms |
| Roster follow-up | 12.955 s | 8.624 s |
| Cancellation preview | — | 11.140 s |
| Approval and cancellation | — | 144 ms |

Times are recorded agent turn durations. Both booking previews spent over 42 seconds on model decisions alone. Discovery, guest lookup and availability together took under 250 ms per proposal. The slower preview consumed 80% of the turn deadline. These are two passing samples after two earlier failures on different builds. They give little evidence about reliability under load or unfamiliar wording.

## Remaining risks

- Business mutations and their audit entries share a transaction. Read and rejection audits still depend on a second transaction with a 500 ms budget. When that fails there is a log entry, with no durable replay queue.
- Conversation expiry does not remove business audit events or operation snapshots. Retention needs explicit rules about how long an operation can be replayed, plus measurements of the cost of that policy.
- A crashed turn may remain pending until the next message after its 90-second lease expires. Each durable step adds a database transaction.
- The planner, grammar and conversation state still interact in many places. A handful of examples cannot estimate error rates for varied wording, timezones or providers.
- Four identities, paced reads and contested bookings provide local regression evidence. Peak throughput, a sustained arrival rate, multi-replica operation and long-run memory usage remain unmeasured.

## Upgrade

Revision 0005 creates the replacement index before dropping the old one. Plan a quiet window and retain all database and credential volumes. Index construction may block writes, and dropping the old index may briefly block reads. All three application services expect the new revision. Stop older workers before applying the migration.

```sh
docker compose stop agent api mcp
docker compose up --build -d --wait
docker compose ps
```

## Reproduction

Start from a fresh checkout with Docker and Python 3.13 available. Run each check separately.

```sh
uv sync --locked
uv run --frozen ruff check .
uv run --frozen ruff format --check .
uv run --frozen mypy --strict app scripts
uv pip check
scripts/check.sh
scripts/check.sh --benchmark-history
DOMESLY_LOAD_SECONDS=30 scripts/check.sh --benchmark
```

See [the model guide](AGENT.md#verify-with-ollama) for the optional extended smoke run. See [1.4.1](REVIEW_1_4_1.md) for earlier results and [the engineering review](SCORECARD.md) for design tradeoffs.
