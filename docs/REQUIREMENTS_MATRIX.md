# Requirements and evidence

The scope follows Problem Statement 2.1 and the [shared project plan](https://chatgpt.com/share/6b22e41e-a0d0-83ee-bb12-fb12250b091f). The application is named **Dual Interface Agentic Service (API & MCP, (Domesly))**.

| Requirement | Where implemented | Verification |
|---|---|---|
| REST and MCP scheduling | [REST routes](../app/api.py), [MCP server](../app/mcp_server.py), [shared service](../app/scheduling.py) | [Schema parity](../tests/test_interfaces.py), [all 13 tools and cross-interface replay](../tests/test_mcp.py) |
| Book, cancel, reschedule and manage members | [Scheduling policies](../app/scheduling.py), [repository](../app/repository.py), [validation](../app/schemas.py) | [REST lifecycle and role changes](../tests/test_rest.py), [MCP lifecycle](../tests/test_mcp.py), [validation](../tests/test_domain.py) |
| Availability and concurrent scheduling | [Exclusion constraint](../migrations/versions/0001_schema.sql) | [Competing organizers, adjacent slots, rollback and stale versions](../tests/test_rest.py), [simultaneous edits across interfaces](../tests/test_domain_quality.py) and [REST versus MCP guest contention](../tests/test_mcp.py) |
| Tool discovery and autonomous selection | [Runtime](../app/agent/runtime.py), [MCP client](../app/agent/client.py), [function calling](../app/agent/providers.py) | [Runtime tests](../tests/test_runtime.py), [planner schema tests](../tests/test_runtime_providers.py), [provider contract test](../tests/test_live_contract.py), [real-model smoke](../scripts/live_smoke.py) |
| Bound retries and verify results | [Execution loop and reconciliation](../app/agent/runtime.py), [operation records](../app/repository.py) | [Provider failures, unknown outcomes and forged results](../tests/test_runtime.py), [interrupted turns](../tests/test_turn_failures.py) |
| Parameterized SQL and structural query validation | [Bound Core statements](../app/repository.py), [PostgreSQL AST guard](../app/query_guard.py) | [Rejected query shapes](../tests/test_guard.py), [literal search and title inputs](../tests/test_rest.py) |
| Secure database and read-only execution | [Pools and read-only transactions](../app/db.py), [grants and time limits](../migrations/versions/0001_scheduler.py), [row-level policies](../migrations/versions/0002_actor_isolation.py) | [Role restrictions and migration checks](../tests/test_database.py), [outage and recovery](../scripts/recovery.py) |
| Identity and resource access | [HTTP boundary](../app/auth.py), [organizer and visibility rules](../app/scheduling.py) | [Token and request controls](../tests/test_boundary.py), [member and outsider access](../tests/test_rest.py) |
| Persistent multi-turn conversations | [Conversation API](../app/agent/main.py), [memory, expiry and execution lease](../app/agent/memory.py) | [Agent workflow, isolation and expiry](../tests/test_conversations.py), [restart demo](../scripts/demo.py) |
| Step logs and audit | [Agent events](../app/agent/runtime.py), [business audit](../app/scheduling.py) | [Step order and redaction](../tests/test_conversations.py), [business audit persistence](../scripts/recovery.py) |
| Docker Compose and automation | [Compose](../docker-compose.yml), [image](../Dockerfile), [lockfile](../uv.lock), [CI workflow](../.github/workflows/ci.yml) | [Fresh-stack test](../scripts/check.sh), [sustained load run](../scripts/load_check.py), [verified results](TEST_REPORT.md) |

Additional 1.3 checks cover [duplicate fields and readiness deadlines](../tests/test_boundary.py), [bounded model responses](../tests/test_provider_limits.py), [maximum calendar pages and DST transitions](../tests/test_domain_quality.py), [version consistency](../tests/test_interfaces.py) and [load harness accounting](../tests/test_load_metrics.py). The [1.4 release notes](RELEASE_1_4.md) link the newer approval, recovery, readiness, intent and performance checks. The [engineering review](SCORECARD.md) separates remaining risks from passing tests.

The automated provider contract test substitutes model responses and exercises real MCP, authentication and PostgreSQL. The separate smoke uses a real local Ollama model through the live adapter. The [1.4.1 report](REVIEW_1_4_1.md) covers queued writes, guest corrections and turn deadlines. The [1.4.2 report](REVIEW_1_4_2.md) covers [cross-interface edits](../tests/test_focus_version.py), [date clarifications](../tests/test_move_resume.py), [catalog probes](../tests/test_catalog_readiness.py) and [history performance](../scripts/history_check.py).

## Public evaluation

[Reviewer instructions](HOSTED.md) cover authentication and the [evaluation script](../scripts/evaluate.py). The [hosted adapter](../app/hosted.py) combines REST, MCP and the agent behind one Vercel URL. [Adapter tests](../tests/test_hosted.py) cover host validation, the SDK and service probes. [Storage tests](../tests/test_hosted_storage.py) check TLS and role selection.

## 1.4.4 verification

| Requirement | Implementation | Verification |
|---|---|---|
| Multi-turn edits and booking context | [Intent parsing](../app/agent/intent.py), [tool policy](../app/agent/policy.py) and [explicit time ranges](../app/agent/windows.py) | [Guest resolution](../tests/test_runtime_guests.py), [cancellation focus](../tests/test_runtime_cancellation.py), [moves](../tests/test_runtime_moves.py), [timestamp and budget tests](../tests/test_explicit_window.py) and [live contract](../tests/test_live_contract.py) |
| History beyond 100 changes | [Version-based pagination](../app/repository.py) | [Cross-interface traversal](../tests/test_mcp.py) and [102-version history](../scripts/history_check.py) |
| Cross-replica throughput and admission | [Capacity runner](../scripts/capacity_check.py) | [Capacity tests](../tests/test_capacity_check.py) and [release measurements](REVIEW_1_4_4.md) |
| Recovery after worker failure | [Private receipts](../migrations/versions/0007_recover_turns.py), [renewable lease](../app/agent/memory.py) and [reconciliation](../app/agent/recovery.py) | [PostgreSQL lease scenario](../tests/lease_scenario.py) and [turn failures](../tests/test_turn_failures.py) |
| Preserve audit outcomes during writer outage | [Local queue and replay](../app/audit_queue.py) | [Read delivery](../tests/test_domain.py), [storage tests](../tests/test_audit_queue.py) and [API container replacement](../scripts/recovery.py) |
| Role isolation, deployment and quotas | [Request budgets](../app/quota.py) and [migration](../migrations/versions/0006_shared_budgets.py) | [Database grants](../tests/test_database.py), [local fallback](../tests/test_quota.py) and [replica benchmark](../scripts/replica_check.py) |
| Operator retention without duplicate execution | [Preview and apply](../scripts/retention.py) | [REST, MCP and snapshot expiry tests](../tests/test_retention.py) |

See the [1.4.4 review](REVIEW_1_4_4.md) for commands, results and limitations.
