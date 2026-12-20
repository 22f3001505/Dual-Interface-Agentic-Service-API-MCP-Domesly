# Dual Interface Agentic Service (API & MCP, (Domesly)) — 1.4.0 verification

For the public submission, see [the Vercel evaluator](HOSTED.md), [submission status](../PROJECT_STATUS.md) and [CI results](https://github.com/22f3001505/Dual-Interface-Agentic-Service-API-MCP-Domesly/actions/workflows/ci.yml).

See the [1.4.1 report](REVIEW_1_4_1.md), [1.4.2 report](REVIEW_1_4_2.md), [1.4.3 report](REVIEW_1_4_3.md) and [1.4.4 report](REVIEW_1_4_4.md) for subsequent reviews and test results.

The local test environment ran ARM64 macOS, Python 3.13.5, uv 0.13.16, Docker Engine 29.1.3, Compose 5.0.0-desktop.1, PostgreSQL 17.12 and MCP Python SDK 1.30.0. The [release notes](RELEASE_1_4.md) map specific defects to regression tests. The [engineering review](SCORECARD.md) covers remaining risks.

## Acceptance

| Check | Observed result |
|---|---|
| Clean Compose project | **360 tests passed** across 306 isolated and 54 integration cases. The integration tests used the running REST API, MCP server, agent and PostgreSQL. |
| Application statement coverage | **96.78%** with 2,345 of 2,423 statements executed. The threshold is 95%. Coverage combines the host suite and all three application processes. |
| Static checks | Ruff lint and format, strict mypy on 32 application and script files, lockfile validation and Compose configuration passed. The local Python dependency audit reported no known vulnerabilities at the time of the run. |
| Local upgrade | Alembic advanced from 0002 to 0004. Counts stayed at 24 appointments, 13 conversations, 49 turns and 70 operations. No pending preview or active turn was present before the upgrade. Both OpenAPI documents reported 1.4.0 and all three readiness endpoints returned 200. |
| Restart demo | The agent recovered the roster after restart. REST verified cancellation at version 4. |
| Dependency loss | MCP and PostgreSQL regained readiness in 7.45 seconds and 1.44 seconds respectively. After each restart, ten consecutive rounds checked replay, readback and a conversation using MCP. With the writer unavailable, a directory read returned 200 and a mutation returned 503. A same-key retry and cancellation each persisted once. |

### What failed during development

- A previous preview could be mistaken for a newer one. [The two-tab test](../tests/test_recovery.py) now checks both meetings after stale, concurrent and replayed replies. Approvals and declines carry an explicit preview ID.
- A partial search for “Ali” could be mistaken for Alice. The integration case checks the absence of a booking before the corrected name, then verifies that a partial removal leaves the roster intact. A one-word correction to a member edit creates a preview. The test verifies the roster again after confirmation.
- A planner could report group availability after checking only one calendar or replace an explicit move with a different time. [A scripted planner with real MCP](../tests/test_live_contract.py) checks the unavailable guest. [Policy tests](../tests/test_runtime.py) check the requested time, preserved duration, target, title and member role. [Conversation tests](../tests/test_recovery.py) reach an eleventh appointment through MCP. [Page tests](../tests/test_calendar_pages.py) cover filters across midnight and the final one-row page.
- A scheduler commit could survive a failed conversation transaction. The [failure test](../tests/test_recovery.py) denies the agent permission to update turns, verifies a 503 and no false completion, advances the lease and retries the original key. An MCP operation lookup recovers the result with one committed booking. A [second worker test](../tests/lease_scenario.py) rejects both a late step and a late reply. Grant changes also turn the affected readiness endpoints red until access is restored.
- An intermediate run passed 359 tests but measured 93.11% coverage after application files changed during collection. The coverage gate failed. The final suite used a fixed source tree and the original threshold.
- One run coincided with a 901-second host sleep. A booking returned 409 after losing its 90-second lease, and a live request failed in the same interval. The affected runs are excluded from the passing counts. They were repeated with idle sleep inhibited only for the test processes. A suspended worker cannot resume an expired lease.
- A three-minute run returned the expected HTTP responses yet recorded **one PostgreSQL deadlock**. The benchmark now fails on this discrepancy. Writers acquire [ordered transaction locks](DECISIONS.md) for affected participants and UTC dates. A deadlock is treated as a retryable service failure. The range exclusion constraint still determines actual conflicts.

## Live model

The live adapter used local Ollama with Qwen 3.5 4B, reasoning effort set to none and a 256-token completion limit. The [extended smoke](../scripts/live_smoke.py) used two phrasings, real directory lookups, verified availability, approval, booking, roster recall and cancellation. REST checked title, times, organizer, guest and status independently. The second scenario also checked that cancellation awaited approval.

Several attempts failed before a booking was authorized. One provider call timed out under concurrent load after a successful first scenario. Another run reached the 60-second turn bound. A smaller context alone still produced an unnecessary participant clarification. After observing a model request spend 12.4 seconds processing its prompt, the per-attempt budget increased from 16 to 25 seconds. The outer limit stayed at 60 seconds. The final planner sends only the tools appropriate to the current selection and removes redundant schema labels. With the same compact schema format and two control functions, a fresh booking request used 3,281 serialized characters of tool descriptions compared with 6,382 for the complete planner catalog. Both checks used Python JSON serialization and excluded messages.

Both final booking scenarios passed with an 8,192-token local context. Each timing comes from the agent’s persisted terminal event. The two slowest individual model calls during proposal generation took 20.84 and 23.26 seconds. The booking confirmations use the saved preview and require no further model inference.

| Agent turn | Rahul | Priya |
|---|---:|---:|
| Booking proposal | 44.598 s | 42.707 s |
| Approval and booking | 255 ms | 182 ms |
| Roster lookup | 11.535 s | 7.206 s |
| Cancellation preview | REST cleanup | 11.372 s |
| Confirm cancellation | REST cleanup | 154 ms |

A separate live benchmark runs two users against private calendars. The host went to sleep during one attempt, which returned 409 after the turn lease expired. The rerun completed both two-turn workflows and four booking races in 22.2 seconds. Both calendars and rosters matched their own actor. Median agent workflow time was 20.11 seconds and the slower workflow took 22.17 seconds. The service recorded four completed turns with no retries and no deadlocks. Other acceptance tests were running on the host.

During earlier runs, the model requested unnecessary roster lookups and supplied incorrect local date filters. The agent now renders a verified roster immediately and computes a recognized calendar interval from the conversation timezone. These samples exercise one small model. They cannot establish general language accuracy, provider uptime or latency percentiles.

## Populated calendar and mixed traffic

The [benchmark](../scripts/load_check.py) creates an isolated Compose project without coverage tracing. It seeds 10,000 historical four-person appointments. Each page measurement includes 100 appointments and their members. Twelve warm measurements follow an excluded first sample. REST alternates query order and verifies that offset, cursor and overlap return identical records. The MCP SDK uses a single initialized session and checks all titles and roster sizes.

The following three-minute measurements come from a release candidate before the last chat navigation and planner changes. The scheduling service and database schema were unchanged. A separate 30-second run checks the final build.

| Calendar page | Samples | p50 ms | p95 ms | p99 ms | Max ms |
|---|---:|---:|---:|---:|---:|
| REST first | 12 | 17.9 | 28.1 | 34.8 | 36.4 |
| REST offset 9,700 | 12 | 28.9 | 35.5 | 36.3 | 36.4 |
| REST cursor | 12 | 15.4 | 18.6 | 19.2 | 19.3 |
| REST overlap | 12 | 16.3 | 19.0 | 19.7 | 19.9 |
| MCP cursor | 12 | 44.7 | 61.3 | 72.0 | 74.7 |

A separate same-build migration comparison measured median REST latency before and after revision 0004. The first page fell from 24.60 to 16.11 ms, offset 9,700 from 376.27 to 28.70 ms, and the equivalent cursor from 32.90 to 16.88 ms. Each measurement used 12 warm samples. The change replaces repeated visibility checks with indexed membership lookups. Results depend on the fixture and host.

### Contention and latency

Four pairs of organizers compete for the same guest in four different slots. Every race requires one booking and one conflict. The winner is replayed with the original key, read through REST and cancelled. Two concurrent users each open a conversation, list a populated calendar and ask who is attending. The harness rotates four identities and verifies the private meeting ID and roster. It counts public requests only. The schedule starts a batch every two seconds or waits for the previous batch to finish if it takes longer.

The dedicated demo run completed **2,340 requests in 180 seconds** at 13 requests per second with ten requests in flight at peak. Each of the 360 races had one winner. The audit delta contained 720 committed changes, 360 replays, 360 conflicts and 720 reads. All 180 agent workflows finished both turns. The harness observed zero deadlocks, unexpected failures, unfinished turns, retries or idle transactions at the end. There was no quota wait.

| Sample | Count | p50 ms | p95 ms | p99 ms | Max ms |
|---|---:|---:|---:|---:|---:|
| REST workflows | 360 | 91.9 | 134.6 | 169.0 | 196.2 |
| Agent workflows | 180 | 141.5 | 191.3 | 226.9 | 244.4 |
| REST requests | 1800 | 15.4 | 73.0 | 95.1 | 148.5 |
| Agent requests | 540 | 54.1 | 89.0 | 109.4 | 132.5 |

A separate run on the same host overlapped with coverage, local inference and other container workloads. The same 2,340 public requests completed over 180 seconds. The REST and demo-agent workflow p95 values reached **575.4 and 901.4 ms**. Summed container CPU averaged 58.79% of one core and the largest sampled service footprint was 117.9 MiB. A short unpaced run completed 962 requests in eight seconds, including 0.70 seconds waiting for rolling quotas. Its 148 races all had one winner. Neither result establishes sustainable capacity.

The resource measurements below belong to the dedicated three-minute run.

| Service | Samples | Mean CPU | Peak CPU | First MiB | Mean MiB | Peak MiB | Last MiB |
|---|---:|---:|---:|---:|---:|---:|---:|
| api | 714 | 5.96% | 39.75% | 74.0 | 74.7 | 87.2 | 74.8 |
| mcp | 714 | 3.40% | 30.46% | 86.0 | 86.4 | 99.0 | 86.2 |
| agent | 714 | 7.10% | 42.04% | 101.9 | 100.7 | 113.7 | 106.7 |
| postgres | 714 | 4.74% | 23.13% | 79.8 | 95.0 | 104.4 | 99.8 |

Across the four services the mean CPU figures add up to **21.20% of one core**.

Docker CLI samples may repeat and miss short peaks. CPU is relative to a single core. The measurements exclude host model inference. These runs cannot establish long-term memory stability, performance across replicas or behavior under a sustained open-loop arrival rate. Hosted CI, hosted model providers and public deployment were outside this verification.

### Final build

A separate 30-second check on the final application code completed 390 public requests at the same 13 requests per second. Each of 60 contested slots had one winner. All 30 demo-agent workflows finished. PostgreSQL recorded zero deadlocks. There were no retries, unfinished turns or unexpected failures. Workflow p95 was 98.2 ms for REST and 165.6 ms for the demo agent. Median page times were 25.4 ms at offset 9,700, 14.4 ms with a REST cursor and 42.2 ms with an MCP cursor. The four services together averaged 17.22% of one CPU core. The largest sampled container footprint was 108.3 MiB for the agent.

## Reproduce

Run from a fresh checkout with Docker and Python 3.13 available. Test projects use their own credentials and volumes. Run the timed checks separately on an otherwise idle host.

```sh
uv sync --locked
uv run --frozen ruff check .
uv run --frozen ruff format --check .
uv run --frozen mypy --strict app scripts
uv run --frozen pip-audit --local --progress-spinner off
uv run --frozen pytest -q -m 'not integration'
DOMESLY_LOAD_SECONDS=6 scripts/check.sh
scripts/check.sh --benchmark
DOMESLY_LOAD_SECONDS=30 scripts/check.sh --benchmark
DOMESLY_LOAD_SECONDS=8 DOMESLY_LOAD_INTERVAL_MS=0 scripts/check.sh --benchmark
```

Follow the [live model walkthrough](AGENT.md#verify-with-ollama) for the optional smoke and concurrent model run. Use synthetic calendars. The live provider receives scheduling details. See the [upgrade instructions](RELEASE_1_4.md) before reusing a 1.3 database.
