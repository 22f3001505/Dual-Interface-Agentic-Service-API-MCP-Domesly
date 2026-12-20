# Engineering review

The earlier checklist gave full credit for passing a fixed collection of tests. It missed a wrong-meeting cancellation, incorrect guest selection, partial availability results and a split terminal audit. Its point totals are retired. The sections below describe the evidence for a local assessment and the risks that remain. A passing test count alone cannot establish a perfect rating.

## Architecture and design

Both public scheduling interfaces use one transaction and authorization layer. The agent has a separate role and uses authenticated MCP for all appointment work. A late worker cannot overwrite a reclaimed turn. No database connection waits on inference.

The hardest boundary is still the gap between a scheduler commit and conversation finalization. Recovery is driven by the next message and can wait out a 90-second lease. During that interval a caller can see a running turn and a committed appointment. A failed lookup leaves an explicit unknown outcome. The coordination mechanism is appropriate for a local service with four registered identities. Larger deployments would need a way to discover and reconcile abandoned work across many accounts.

## Technical correctness

The strongest evidence is the test that denies the agent permission to finalize a real booked meeting. On retry after lease expiry, a read-only operation lookup restores the result and the database shows exactly one write. The two-tab test independently checks both appointments after replay. Other tests verify guest identity, a busy participant omitted by a planner, stale versions, transaction rollback and concurrent booking.

A small model still chooses actions inconsistently. The agent can enforce exact targets and recognized language patterns, but an unsupported phrase may require another turn. The offline grammar handles one member change at a time. A live preview is a meaningful human review step, especially for requests outside the supported grammar. Read audit inserts remain best effort during a writer outage.

## Code quality and style

Pydantic validates persisted proposals, drafts and recovery checkpoints. Typed scheduling requests and shared output schemas reduce adapter drift. Test coverage includes real HTTP, MCP, migrations, model stubs and fault injection.

The planner loop still carries dynamic dictionaries for observations and temporary state. Coordinating the grammar, planner and runtime remains the most expensive area to maintain. Some tests have to simulate database privileges and time through an administrator in a disposable project. Hosted CI execution and portability beyond the tested host remain unverified.

## Performance and efficiency

A late calendar page now has a cursor path and an optimized visibility check. Calendar reads batch memberships. The updated load harness checks database outcomes, including deadlocks, alongside the HTTP responses.

The price of deterministic lock order is serialization even for disjoint appointments on the same participant-day. Every durable step also incurs a transaction. The benchmark is closed-loop, uses a small fixed directory and cannot predict performance under a sustained arrival rate, multiple replicas or provider saturation. Host inference costs are outside the Docker CPU and memory figures. See the [measurements and limits](TEST_REPORT.md).
