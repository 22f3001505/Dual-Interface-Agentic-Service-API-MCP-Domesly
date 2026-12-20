# Dual Interface Agentic Service (API & MCP, (Domesly)) — Demonstration guide

## Run the local stack

```sh
cp .env.example .env
docker compose up --build -d --wait
docker compose ps -a
python3 scripts/demo.py --restart
```

Use a fresh stack or ensure tomorrow's 10 AM and 11 AM slots are free on the seeded calendars. The demo prints the conversation ID, meeting ID and recorded steps. It cancels its own booking. Keep `LLM_PROVIDER=demo` for this script. For broader requests, see the [live-provider setup](AGENT.md).

## Walk through the assessment

| Time | Show | Evidence |
|---|---|---|
| 0–1 min | Docker services and the two scheduling interfaces | PostgreSQL, REST, MCP and agent are healthy. Bootstrap and migration exit successfully. |
| 1–3 min | Book through REST and add a member using an independent MCP client | Both calls work on the same appointment ID. Follow the runnable [interface example](INTERFACES.md). |
| 3–6 min | Run `python3 scripts/demo.py --restart` | The agent finds Rahul, checks availability, books, adds Priya, moves the meeting and recalls the roster after restart. |
| 6–7 min | Confirm cancellation and inspect the trace | The preview leaves the meeting scheduled. The script submits the preview ID with “yes” to cancel it. REST verifies version 4. |
| 7–9 min | Show concurrent booking, rollback and database privileges | Run the targeted tests below or open the [test report](TEST_REPORT.md). |
| 9–10 min | Explain retry and recovery | A lost write response is reconciled by operation ID. An interrupted confirmation cannot be reused. |

```sh
uv sync --locked
uv run --frozen pytest -q tests/test_rest.py tests/test_guard.py tests/test_database.py
```

These targeted tests use the stack started above. The full `scripts/check.sh` launches its own stack and exercises PostgreSQL restart there.

## Questions to rehearse

- **What keeps REST and MCP consistent?** Both use `scheduling.execute` and the same schemas, ownership checks and transactions. The same actor and operation ID can reconcile a booking across both interfaces.
- **Why can two users see the same free slot?** Availability is a snapshot. A PostgreSQL exclusion constraint lets only one conflicting write commit.
- **What happens if a reschedule conflicts?** Changing the parent time cascades to every participant reservation. An exclusion violation rolls the entire update back, including the operation claim. The original reservation survives.
- **Why parse statements when values are bound?** Binding keeps values out of SQL syntax. Parsing catches unsafe read templates. Restricted credentials and read-only transactions supply separate enforcement.
- **How does the model affect permissions?** The model proposes a tool call. The runtime validates the action and its references, requires confirmation for live writes and checks the tool result. MCP and the scheduler still authenticate and authorize the operation.
- **What survives a restart?** Conversations, verified references, pending proposals with an expiry, committed operation snapshots and audit events. After lease expiry the agent can finish interrupted planning and restore a verified receipt in the background. A staged write without a receipt waits for the next authenticated message to check its operation through MCP.
- **What would an enterprise deployment need?** Production identities, upstream rate controls, a scheduled retention policy, monitored availability and tested restores. See the [security model](SECURITY.md).
