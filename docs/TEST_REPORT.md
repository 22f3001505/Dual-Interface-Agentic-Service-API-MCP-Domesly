# Verification report

The 1.8.1 disposable Compose run passed **741 Python tests** with **97.45% application statement coverage**. The run included 45 tests for the [calendar integration](INTEGRATIONS.md). The frontend passed **25 unit tests** and **22 standalone scenarios each in Chromium and WebKit**. The Compose run also exercised a separate connected Chromium workflow. Ruff, formatting and strict mypy passed. See [GitHub Actions](https://github.com/22f3001505/Dual-Interface-Agentic-Service-API-MCP-Domesly/actions/workflows/ci.yml) for independent CI results.

## End-to-end checks

| Check | Observed result |
|---|---|
| [Scheduling and retries](../scripts/evaluate.py) | The client discovered 14 MCP tools, checked a missing record, booked via MCP and replayed the operation over REST. Reusing the key with different input returned HTTP 409 and left the booking unchanged. |
| [Agent and history](../scripts/evaluate.py) | The agent inspected the booking, resolved “it” and requested approval. After confirmation, history contained one booking and one cancellation. |
| [Calendar relay](../tests/test_calendar_integration.py) | The evaluator signed a notification from the synthetic cancellation. The mock partner returned 401, 429 and two 503 responses. After a queue restart and manual retry, the same event ID reached the partner once. |
| [Connected calendar](../frontend/e2e/connected.spec.ts) | Chromium created an appointment through REST and cancelled it through the agent after confirmation. The browser displayed the current cancelled record. History contained exactly two committed versions and browser storage contained no live title, ID or token. |
| [Local calendar](../frontend/e2e/layout.spec.ts) | Checked keyboard focus, partially occupied hours, a five-minute appointment at 23:55, long titles, and opening current details from an earlier message. Separate scenarios cover clock changes, competing tabs, unknown date qualifiers, malformed move requests, user-initiated history pagination and calendar refresh when the activity log stalls. |
| [Public Vercel checks](HOSTED.md#public-checks) | Both URL aliases served the expected version and current assets. All three readiness routes returned 200 and three protected routes returned 401 without a token. All 15 Chromium checks on the short URL passed, including mobile, moving a booking to tomorrow at 5 PM, crossing a month boundary and a real invocation of the partner simulator. |
| [Connected assistant](AGENT.md) | With an operator-issued synthetic token on the short URL, the browser displayed calendar and availability replies, then booked a meeting, checked its roster, added Rahul, made him optional, removed him, moved the appointment and cancelled it after approval. Next and upcoming queries found the future booking. Typing “Decline” kept it scheduled and “Yes please!” confirmed the new cancellation preview. REST history verified the six writes in order. |
| [Local language model](AGENT.md#verify-with-ollama) | An isolated 1.8.0 Compose run of `python -m scripts.live_smoke --extended` against local Ollama with Qwen 3.5 4B passed both booking scenarios. Checks included tool selection, approval, roster lookup, conversation context, REST readback and cancellation. The hosted deployment remains on the demo planner. |
| [Managed accounts](SECURITY.md#operator-managed-accounts) | In a separate disposable deployment, the agent booked for two managed users. Synthetic directory access was rejected. After rollout, rotation and removal rejected stale tokens and the replacement token showed the updated timezone. |
| [Hosted restore](HOSTED.md#verify-a-hosted-snapshot) | Two logical restores from a read-only Neon snapshot passed in isolated PostgreSQL 18 containers. Schema revision, counts for ten tables, selected privileges and policy count matched. The three role-specific readiness queries passed. This drill creates no retained backup. |
| [Restart](../scripts/demo.py) | The agent retrieved the roster after restart. REST verified the cancelled appointment at version 4. |
| [Outage recovery](../scripts/recovery.py) | A directory read succeeded during the writer outage. A write returned 503. Deferred audits survived API replacement. After MCP and PostgreSQL restarts, retry and cancellation each committed once. |
| [PostgreSQL restore](../scripts/recovery.py) | A logical dump restored into a fresh database in the same disposable cluster. The cancelled appointment, two receipts, two committed changes, conversation steps and reader permissions were present. This uses existing database roles and does not exercise a hosted restore or key recovery. |

CI runs the demo planner and simulates model responses in [provider contract tests](../tests/test_live_contract.py). A separate authenticated [Vercel evaluation](HOSTED.md#for-reviewers) also passed discovery, booking, replay, rejection and cancellation against Neon.

To reproduce the CI checks, follow [Develop and verify](../README.md#develop-and-verify). Use `DOMESLY_BROWSER_INTEGRATION=1 scripts/check.sh` after [installing the UI dependencies and Chromium](../README.md#run-the-frontend-locally). The [test script](../scripts/check.sh) creates and removes its own Compose project. It combines coverage from the test runner, REST, MCP and the agent.

## Local benchmarks

These samples used Docker Desktop on one ARM64 Mac with 10 virtual CPUs and about 7.7 GiB allocated to Docker. They describe the indicated revisions and workloads. Hosted capacity and sustained multi-host load remain unmeasured.

| Workload | Revision | Result |
|---|---|---|
| [REST capacity](../scripts/capacity_check.py) | 1.8.1 | All 2,176 requests succeeded. Read p95 was 61 ms at 16 clients and 481 ms at 64. Throughput fell from 518 to 334 requests/s. Both REST processes peaked at 75.5 MiB. The agent quota admitted exactly 59 of 80 burst requests. The previous run shows how much these local measurements can vary. |
| [REST capacity](../scripts/capacity_check.py) | 1.8.0 | All 2,176 requests succeeded. At 16 clients throughput was 246 requests/s with 107 ms read p95. At 64 clients it fell to 116 requests/s with 1,400 ms read p95. The agent burst admitted 59 reads and rate-limited 21 as expected. The two REST processes peaked at 80.6 and 83.2 MiB. No deadlocks or unfinished turns were reported. |
| [Two replicas per service](../scripts/load_check.py), 60 seconds | 1.7.0 | One winner in each of 240 booking races. No unexpected failures across 1,380 requests. REST and agent workflow p95 were 99.5 ms and 146.7 ms. No database deadlocks or unfinished turns were reported. |
| [REST capacity](../scripts/capacity_check.py) | `1f838e9` | All 2,176 requests succeeded. Throughput reached 228 requests/s at 16 clients and fell to 160 at 64. Read p95 rose from 107 ms to 985 ms. The two REST processes peaked at 76.9 and 83.3 MiB. |
| [History pagination](../scripts/history_check.py) | `a9154ff` | After 100,000 reads of one appointment, history lookup p95 was 20.4 ms over 30 samples. Pagination then returned 102 changes without gaps or duplicates. |
| [Local model](../scripts/live_smoke.py) | `1f838e9` | Two Ollama workflows with Qwen 3.5 4B completed booking previews, confirmation, attendee lookup and REST verification. The second also cancelled the meeting. |

Use Docker Compose 2.24.4 or later for the replica overrides. Run each benchmark separately after `uv sync --locked` to avoid competing for resources.

```sh
DOMESLY_LOAD_SECONDS=60 scripts/check.sh --benchmark-replicas
scripts/check.sh --benchmark-capacity
scripts/check.sh --benchmark-history
```

For an additional mixed workload, `scripts/check.sh --benchmark` seeds 10,000 appointments and measures calendar pagination, booking contention and agent requests for 180 seconds. Use `DOMESLY_LOAD_SECONDS=30 DOMESLY_LOAD_LANES=2 scripts/check.sh --benchmark` for a shorter run. The [Ollama guide](AGENT.md#verify-with-ollama) covers the separate live-model test.
