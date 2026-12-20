# Dual Interface Agentic Service (API & MCP, (Domesly)) — 1.1 assessment changes

This release follows the 93/100 review of version 1.0.0.

| Review finding | Change and verification |
|---|---|
| Availability and booking treated the organizer differently | Both include the organizer automatically and return the same validation error for an explicit duplicate. A REST regression test covers both operations. |
| The offline planner lost a booking across separate date and time replies | The agent saves the booking draft between turns and resolves relative dates when the user supplies them. Tests cover separated replies and a reply arriving after midnight. |
| The real model path needed verification | The real-model smoke script checks tool-driven planning, confirmation, REST state and a follow-up. A model that finishes with prose after a successful tool read gets a locally rendered answer based on the verified result. |
| The agent looked ready while MCP was down | The agent probes MCP and PostgreSQL. A disposable Compose run stops and restarts MCP and checks both readiness transitions. |
| MCP allowed origins used a fixed port | Loopback origins use the published Compose port. The independent MCP client connects with that origin and verifies that an unrelated origin is still rejected. |
| Ownership relied on application checks | Migration 0002 adds PostgreSQL row policies for appointments, memberships, reservations, operations, audit records and conversations. Direct role tests check visibility, mutation scope and transaction cleanup. |
| Sustained reliability lacked a measured run | The load check exercises concurrent booking, idempotent replay, readback and cancellation in a disposable project. See the [verification report](TEST_REPORT.md) for the measured run. |

Run `docker compose up --build -d --wait` to upgrade existing local volumes. The migration installs policies and functions without rewriting appointment or conversation records. The live-model smoke is opt-in. The default agent uses the offline planner.
