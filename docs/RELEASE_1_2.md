# Dual Interface Agentic Service (API & MCP, (Domesly)) — 1.2 assessment changes

| Prior review finding | Change |
|---|---|
| Common offline requests triggered a generic clarification | The offline grammar accepts calls, leading durations, titles and polite phrasing. An ambiguous spoken clock asks AM or PM and preserves the draft. |
| Valid uppercase appointment UUIDs failed result verification | The runtime canonicalizes tool arguments through the shared schema before checking references, proposing changes or comparing results. |
| A failed writer could turn a successful read into a 503 | A successful reader transaction now returns its result when the audit writer is unavailable. The service reports the missing audit insert in structured logs. Mutations retain their atomic audit transaction. |
| Each agent tool call initialized a new MCP session | The agent reuses its session through discovery and execution in one turn. An interrupted transport is discarded and reconciliation reconnects with the same operation ID. |
| Live readiness ignored model configuration | The live probe validates settings, authenticates to the model catalog and checks the configured model ID. |
| The load run had one organizer and staggered, uncontended slots | Two organizers now race for a common guest in each slot while all four actors exercise the conversational API. The test checks every winner, conflict, replay and cancellation. |
| The repository had no commits | The archived 1.1.0 contents form the baseline commit. The 1.2.0 commit records the changes and verification evidence. |

Use `docker compose up --build -d --wait` to refresh the services on existing local volumes. The release keeps Alembic revision `0002`. The historical report is available at `v1.2.0:docs/TEST_REPORT.md`.
