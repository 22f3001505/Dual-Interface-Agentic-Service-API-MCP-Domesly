# Local engineering scorecard

The four categories carry equal weight. Each row is a 50-point acceptance check. The score counts passed checks, with no partial credit for an unverified row. This is a project-specific rubric for the local assignment. A complete score means the release passed all 20 checks on the documented workload. It does not certify arbitrary language understanding, production capacity or hosted deployment.

## Checks defined for the 1.3 review

| Area | Check | Acceptance condition |
|---|---|---|
| Architecture | Boundaries | REST and MCP share scheduling rules. Importing REST loads neither the agent nor MCP SDK. |
| Architecture | Concurrency | Independent async transactions, bounded pools, one active turn per conversation and no connection held across model calls. |
| Architecture | Readiness | Dependency probes overlap, have an overall deadline and return 503 during outages. |
| Architecture | Storage | Role-specific credentials, transaction-local actor context and database-enforced conflicts and visibility. |
| Architecture | Delivery | A clean Compose project builds, migrates, reaches readiness and persists state across restarts. |
| Correctness | Lifecycle | Both interfaces cover booking, lookup, edits, membership, cancellation, history and retry. |
| Correctness | Ambiguity | All five malformed cancellation cases in this review fail without an edit or a committed operation. |
| Correctness | Races | Simultaneous REST and MCP contenders yield one winner. Concurrent duplicate keys yield one change. A failed move preserves the old slots. |
| Correctness | Agent | Demo restart workflow, two live model scenarios, ambiguous guest and time requests, confirmation and response-loss reconciliation pass. |
| Correctness | Input and access | Date and timezone boundaries, authorization, query guard, read-only role and outage checks pass. |
| Quality | Static checks | Ruff lint, formatting and strict mypy for app and scripts pass. |
| Quality | Tests | Full suite passes with at least 95% combined application statement coverage. The verification script enforces the floor. |
| Quality | Contracts | OpenAPI, MCP and the locked project version agree. Tool fields and output shapes match. |
| Quality | Documentation | Runnable examples, architecture and trade-offs, evidence, release notes and operational limits match the code. |
| Quality | Reproduction | Dependency lock and local package audit pass. Extracted source runs isolated tests and validates Compose. Git bundle restores the revision. |
| Performance | Latency | On the release workload both REST and agent workflows reach p95 below 500 ms and p99 below 1 second. |
| Performance | Throughput | Four contested slots and one agent workflow per two seconds over 180 seconds. At least 10.5 public requests/s and zero unexpected outcomes. |
| Performance | CPU | Release workload averages below one CPU core across all four services. Measure the cost of constructing the local tool catalog before and after. |
| Performance | Memory | Every service stays under 256 MiB of sampled Docker memory use. Report observed ranges and how samples were collected. |
| Performance | Bounded work | Batched calendar membership reads, bounded pages, bounded provider reply size, capped retries, step and turn budgets, and one MCP initialization on the healthy multi-read path. |

The latency, throughput and resource budgets are local engineering targets chosen for this evaluation. They are not customer service-level commitments. Use release images without coverage tracing for latency and resource measurements.

## Results

| Category | 1.2.0 | 1.3.0 | Evidence for the change |
|---|---:|---:|---|
| Architecture and design | 150/250 | 250/250 | [Import boundaries](../tests/test_interfaces.py) and [overlapping probe deadlines](../tests/test_boundary.py) pass. Transaction and lease controls remain in place. |
| Technical correctness | 100/250 | 250/250 | [All five cancellation cases](../tests/test_rest.py), [guest and move clarifications](../tests/test_runtime.py), and [timezone boundaries](../tests/test_domain_quality.py) pass. |
| Code quality and style | 150/250 | 250/250 | Strict mypy found five errors in 1.2. The release passes strict checking and [enforces the coverage floor](../scripts/check.sh). |
| Performance and efficiency | 200/250 | 250/250 | Both builds meet the local latency, throughput, CPU and memory targets. The release adds [bounded provider reads](../tests/test_provider_limits.py). |
| **Total** | **600/1,000** | **1,000/1,000** | **Passed checks rose from 12 to 20.** |

The baseline uses the same four-category checklist, including its stricter requirements for request ambiguity, provider limits and automated coverage enforcement. A failed subcondition costs the entire 50-point row. The earlier 98/100 used a different feature-weighted rubric. These numbers are internal acceptance scores, not independent employer ratings.

The archived 1.2 release retained credit for its working lifecycle and race controls. Its original 155 isolated tests passed again. The new cross-interface booking race, concurrent idempotency and failed-move rollback tests passed against its Compose services. The old release failed the five cancellation probes and additional tests for DST and guest handling. Its prior recorded coverage exceeded 95%, but the script did not enforce that threshold. The [test report](TEST_REPORT.md) includes the release results, the earlier live model failures, and the limits of the performance comparison.
