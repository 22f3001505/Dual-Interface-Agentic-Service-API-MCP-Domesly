# Domesly 1.3 verification

The local checks ran on ARM64 macOS with Python 3.13.5 on the host, Docker Engine 29.1.3, Docker Compose 5.0.0, PostgreSQL 17.12, MCP Python SDK 1.30.0 and uv 0.13.16. Docker reported ten CPUs and about 7.65 GiB of memory. See the [four-category scorecard](SCORECARD.md) and [implementation changes](RELEASE_1_3.md).

## Final checks

| Check | Result |
|---|---|
| Clean Compose suite | **257 passed**, with 218 isolated tests and 39 integration cases. No failures or skips. |
| Application statement coverage | **96.59%** across the host and measured containers, with 1,813 of 1,877 statements executed. The check fails below 95%. |
| Concurrency | REST and MCP competed for one shared guest and produced one winner. Two version-1 edits across interfaces produced one change and one stale-version rejection. A failed move retained original slots. Concurrent duplicate keys produced one booking. |
| Recovery | The agent recalled members after restart. REST verified cancellation at version 4. MCP and database outages returned 503 on the dependent readiness routes, then 200 after recovery. During writer loss, a directory read returned 200 and a write returned 503 with no new appointment. |
| Adapter and model boundaries | A simulated lost response after a real MCP commit triggered a new session and operation lookup. The booking was submitted once. Healthy discovery and two reads shared one MCP initialization. All three planning steps reused one provider client. |
| Code and dependencies | Ruff lint and format, strict mypy on 26 application and script files, uv lock validation and the local Python dependency audit passed. The audit reported no known vulnerabilities at the time of the check. |
| Local deployment | PostgreSQL, API, MCP and agent healthy. Both OpenAPI documents reported 1.3.0. The regular stack uses the demo planner. |

## Review and corrections

| Check | What the review found | Verification after the change |
|---|---|---|
| Cancellation preconditions | Five requests cancelled version 1 despite malformed or misplaced fields. They used `expected_version=1.0`, two different versions, a misspelled version key, a version in the JSON body or two idempotency headers. | The five probes each returned 422. The integration test checks the meeting, operation lookup and history before a valid cancellation with the same key. |
| Boundaries and async execution | Importing the REST application loaded the MCP SDK and planner. Scheduler readiness checked database roles sequentially. | A clean Python process imports REST without loading either. A simulated stalled database starts both checks and sees both cancelled on deadline. |
| Time and resource limits | Repeated local hours and nonexistent wall times were mishandled when passed as native zoned datetimes. Live HTTP replies had no byte cap. | Tests use US and UK transitions, check localized history and preserve sub-minute details. Streaming tests reject oversized, compressed and malformed responses. |
| Calendar access | History lookups hydrated an unnecessary roster. | The visibility query selects the version alone. A synthetic 100-meeting page uses two compiled SQL queries with limits of 100 and 2,100 rows. The closed four-person deployment cannot supply 21 real members per appointment. |
| Upgrade from 1.2 | An existing volume held synthetic load and cancellation records. | Before and after rebuilding, row counts were unchanged at 365 appointments, 90 conversations, 90 turns, 730 committed operations and 1,900 audit events. Alembic stayed at `0002`. |
| Protocol CPU cost | Discovery generated every tool schema on each request. | Median host process CPU for `await list_tools()` over 100 calls after warm-up fell from 5.094 ms to 0.797 ms. This times catalog preparation only. It excludes wire serialization, authentication and transport. |

## Live model and recovery

The extended smoke used local `qwen3.5:4b` with Ollama 0.40.24, identity-encoded HTTP responses, reasoning effort `none` and a 256-token completion limit. The agent used the actual MCP server, authenticated directory, operation records and PostgreSQL.

Three earlier runs caught a missing guest in a proposal, an unresolved participant during availability, and a follow-up directory search that replaced a correct two-person attendance list. The first two stopped before confirmation. The third had booked the requested participants correctly and the test cleaned up the booking. The runtime now checks guest choices, allows a single correction within its planning limit, and returns the verified attendance list immediately. Deterministic regressions cover these failures.

The final extended run passed both prompts. Each required a guest lookup, availability check and confirmed booking. REST verified the title, start, end, organizer and guest. The agent retrieved both rosters. The second workflow confirmed cancellation through the agent, with REST checking the scheduled state before approval and the cancelled state afterwards. The first test cancelled its meeting through REST during cleanup.

| Server-side turn | Rahul | Priya |
|---|---:|---:|
| Live booking proposal | 19.962 s | 37.209 s |
| Confirmation and booking | 68 ms | 44 ms |
| Attendance | 6.048 s | 8.776 s |
| Cancellation proposal | — | 6.569 s |
| Cancellation confirmation | — | 51 ms |

The second proposal recovered from one model request timeout after 15.002 seconds. These eight turn durations come from the agent step log. Two workflows with one model provide functional evidence only. Provider response times and language behavior can vary.

## Release performance

The host harness ran the same paced schedule on two separate Compose projects with coverage disabled. Each run issued **1,980 public requests over 180 seconds**, averaging **11 requests/s** with up to **nine in flight**. Two organizers raced for the same guest in each of 360 slots. Every race produced one booking and one conflict. The winner’s replay, readback and cancellation were verified. All 90 demo-agent workflows created a conversation and checked the calendar through MCP. There were **zero unexpected outcomes**. Internal MCP, readiness and SQL calls are excluded from the public request count.

The 1.2 project had five cancelled records from the initial probes. The 1.3 project started empty. Each workflow includes several HTTP requests. Latencies are client wall-clock milliseconds using inclusive percentiles.

| Sample | Count per release | 1.2 p50 | 1.2 p95 | 1.2 p99 | 1.3 p50 | 1.3 p95 | 1.3 p99 | 1.3 max |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| REST workflows | 360 | 71.3 | 102.2 | 210.6 | 70.4 | 85.8 | 168.9 | 260.8 |
| Agent workflows | 90 | 64.9 | 95.1 | 129.9 | 55.2 | 70.6 | 92.4 | 159.1 |
| REST requests | 1800 | 15.1 | 46.3 | 72.5 | 14.2 | 45.9 | 62.3 | 144.6 |
| Agent requests | 180 | 42.9 | 64.9 | 91.2 | 33.9 | 47.9 | 64.2 | 97.4 |

The observed workflow p95 fell by 16.0% for REST and 25.8% for the demo agent. Both runs used the same offered request rate.

### Container resources

The host streamed Docker stats for the four release services. Each row below reports a mean CPU percentage relative to one core and observed memory in MiB. Docker CLI frames can repeat the same underlying reading. Sampled maxima can miss short peaks. The local model ran separately and is excluded.

| Service | 1.2 mean CPU | 1.3 mean CPU | 1.2 peak memory | 1.3 first | 1.3 min | 1.3 mean | 1.3 peak | 1.3 last |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| api | 4.70% | 4.63% | 99.4 | 73.5 | 73.5 | 74.0 | 85.2 | 74.1 |
| mcp | 2.40% | 1.92% | 104.5 | 85.3 | 85.3 | 85.6 | 96.8 | 85.6 |
| agent | 3.07% | 2.98% | 109.3 | 90.3 | 90.2 | 94.8 | 108.6 | 97.2 |
| postgres | 3.23% | 3.03% | 102.1 | 52.4 | 52.4 | 58.7 | 63.6 | 60.6 |

The four services averaged about 13.4% of one core in 1.2 and 12.55% in 1.3. The release harness sums the means before rounding individual rows. Docker reported 718 frames per service in the baseline and 716 in the release run. These are two local observations. System activity, cache state and contention can affect the timings. This paced run establishes correctness at the offered rate. It does not establish maximum throughput, long-term memory stability or production tail latency.

## Reproduce

```sh
uv sync --locked
uv run --frozen ruff check .
uv run --frozen ruff format --check .
uv run --frozen mypy --strict app scripts
uv run --frozen pip-audit --local --progress-spinner off
scripts/check.sh
scripts/check.sh --benchmark
```

The scripts create disposable Compose projects and leave the regular stack and its volumes alone. The suite retains combined coverage in `.coverage`. See [the Ollama instructions](AGENT.md#verify-with-ollama) for the separate live smoke. Hosted CI execution, hosted models, public identity and production capacity remain unverified.
