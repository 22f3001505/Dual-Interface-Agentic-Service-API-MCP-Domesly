# Engineering decisions

## 1 · Keep the scheduling rules together

Use a single Python package with separate REST, MCP and agent entry points. Both scheduling adapters dispatch to `scheduling.execute` and the same Pydantic contracts. FastAPI provides OpenAPI. The [MCP SDK](https://github.com/modelcontextprotocol/python-sdk/tree/v1.x) provides protocol framing, initialization, tool discovery, invocation and JSON Schema support. The pinned v1.30.0 client and server use the [2025-11-25 Streamable HTTP protocol](https://modelcontextprotocol.io/specification/2025-11-25/basic/transports). This is the tested interoperability target. Protocol upgrades require contract tests.

Separate processes allow direct API use during a planner outage. They increase the total number of database connections. A single image keeps releases aligned. Compose builds that image once through `bootstrap`. Each service uses its own startup command.

## 2 · Make overlaps a database invariant

Availability checks are useful for planning. Concurrent users can both see a free slot. PostgreSQL compares the attendee and the half-open range for every active reservation through a GiST exclusion constraint. A second overlapping transaction fails, including when organizers differ. A slot per person costs extra writes. It also makes cancellation and member removal easy to inspect. An application lock would need coordination across both processes.

A reschedule locks one parent row. A composite foreign key cascades times to every attendee. On any conflict the change, operation claim and success audit event roll back together. Successful edits increment `version`. Direct clients can pass `expected_version`. The agent attaches it to existing-meeting changes.

## 3 · Use bounded Core expressions and PostgreSQL parsing

[SQLAlchemy Core](https://docs.sqlalchemy.org/en/20/core/sqlelement.html) makes bound values, joins and transaction boundaries explicit. [Psycopg](https://www.psycopg.org/psycopg3/docs/basic/params.html) supplies async PostgreSQL connections. [pglast](https://pglast.readthedocs.io/en/latest/) provides a PostgreSQL parse tree for the read guard. It preserves PostgreSQL-specific operators and casts without translating to another dialect. That choice adds a native dependency. Its AST and the driver placeholder convention are pinned and tested.

Reads use repeatable snapshots across appointment and member queries. Writes use read committed so a worker waiting for a duplicate key can see the winning operation in its next statement. PostgreSQL grants, timeouts and row limits remain independent of parsing.

## 4 · Recover lost responses by identity

A key is unique per actor. A saved fingerprint covers the tool, defaulted arguments, sorted guest IDs and UTC instants. A replay returns the original snapshot even if the meeting later changed. Clients wanting current data should fetch the appointment. A failed transaction leaves no committed key, so the key can be reused after a confirmed rejection.

For messages the turn ID is derived from the conversation ID and message key. A turn can make several reads and one change. Its mutation ID is derived from the turn ID. A lost response triggers a lookup of that operation under the same actor. An absent result cannot establish rollback while another transaction is running. The reply reports uncertainty and gives the operation ID. This avoids automatic retries of an uncertain write. The trade-off is storage for snapshots and the need for operator review after some failures.

## 5 · Delegate planning, constrain execution

The live provider selects function calls from discovered schemas. The runtime authorizes tools, validates proposals, handles confirmations, reconciles outcomes and renders replies from verified data. This produces predictable, testable answers with less language variety. The offline planner exercises the same path using deterministic examples. It has a smaller vocabulary.

A short Postgres lease prevents overlapping turns. Structured state stores verified IDs and exact pending changes. This removes the need for a distributed cache in the local deployment. Requests to a busy conversation receive 409. Another process can recover an expired lease on the next request without replaying the old action.

## 6 · Keep assessment identities local

A short-lived Ed25519 token ties each request to a registered synthetic user. Only the operator job receives the signing key. This lets the reviewer demonstrate ownership checks without registering a third-party account. The operator can mint any demo identity. A public service would use a trusted identity provider, scoped authorization, audited provisioning, rotation, TLS and a deployment-specific MCP authorization flow.

## 7 · Require a durable audit destination for successful reads

The reader completes its own scoped PostgreSQL transaction. Successful reads try to persist an audit record in a separate transaction with a 500 ms budget. On error or timeout the service attempts a volume-backed queue insert under a separate one-second deadline. The service logs the fallback outcome. It releases a successful read only after one destination acknowledges the event. A disabled, full or unreachable queue during a writer outage makes the read unavailable. Existing errors keep their status. Recovery deduplicates on the same event UUID. Scheduling writes still commit with their audit records in the same transaction.

## 8 · Reuse MCP transport within each turn

Discovery and tool calls use one SDK session and one HTTP pool per actor and turn. A failed or timed-out transport is closed. Safe retries and post-write reconciliation open a new connection using the same actor, correlation ID and operation key. No session or token is shared across turns.

## 9 · Precompute protocol contracts and separate readiness probes

Build all MCP definitions once per MCP process. Each discovery receives a deep copy so a caller or SDK cache cannot modify a later response. The adapter checks the success or failure envelope and validates successful payloads with the compiled Pydantic model that defines each output schema. It serializes the validated values to both text and structured content. Contract tests check both encodings against the advertised schema. This avoids walking the full schema in Python on the event loop for every calendar page.

The shared HTTP factory accepts a readiness function. The scheduler checks both database roles concurrently. Only the agent imports the planning and MCP client dependencies and probes the model catalog. An overall three-second deadline leaves time for the Docker health client to receive an unavailable response.

## 10 · Reject ambiguous changes at the transport boundary

HTTP requests can repeat headers and scalar query parameters. Multiple JSON fields can also decode to the same name. Reject those ambiguities before calling the scheduling service. Checking object keys adds a parsing pass over a body capped at 64 KiB. Existing clients can still send an empty JSON object on cancellation. Unexpected body fields, misspelled version options and non-integer preconditions fail validation. The scheduler continues to check versions under the appointment row lock.

## 11 · Verify the proposed participants

A model can find someone correctly, then omit them from the booking call. The live planner receives the resolved identifiers as choices. The runtime checks the requested window and guest list against the availability observation and calls the tool again if necessary. A missing resolved guest gets one planning correction inside the existing step budget. Repeated omissions lead to clarification. This favors a clarification when an intentional omission cannot be distinguished from a model mistake. The user still approves the exact live proposal before any write.

## 12 · Bind a human decision to one preview

A conversation serializes work, but two clients can display different previews at the same time. Store a random proposal ID with the original preview and require it on the decision. Check the binding under the conversation lock before reserving a new turn. Replaying a consumed or replaced preview returns a conflict. Replaying the completed decision itself returns its original result. This distinction requires a client change and prevents a delayed approval from targeting a newer request.

## 13 · Recover across the two commit boundaries

The agent has no scheduler table privileges. It checkpoints its intended change before submission, then calls the MCP tool with a deterministic operation ID. The reply, state, lease release and terminal step share one agent transaction. After a crash, one worker takes a new deadline for the old turn. Each step checks the active turn and deadline under lock. Recovery reads the operation through MCP without holding a database connection and verifies the stored result against the checkpoint. Missing evidence yields an unknown outcome. No automatic retry creates another appointment.

Since 1.4.1 a new turn starts with an explicitly empty checkpoint. If recovery observes it under the conversation lock, the old worker has yet to stage any change. Taking the new lease prevents the old worker from staging one later. The agent can report the interruption without directing the caller to a nonexistent operation. A legacy running turn with a null checkpoint still needs the conservative unknown outcome.

## 14 · Order reservations before enforcing exact conflicts

PostgreSQL's range exclusion constraint protects the calendar even when multiple processes issue writes. A mixed run revealed a deadlock while competing bookings returned the expected HTTP outcomes. The writer now obtains transaction-scoped advisory locks in sorted order for each affected participant and UTC date before inserting or moving reservations. Moving an appointment covers the original and new dates. A half-open range ending at midnight excludes the following date. Each key combines a 40-bit UUID prefix and a 22-bit date ordinal. Collisions can introduce harmless extra waiting. Disjoint appointments on the same participant-day also serialize. The full UUID and precise time range remain subject to the exclusion constraint. A deadlock returns a retryable service error, never a claim that a slot is occupied.

## 15 · Seek through visible calendar rows

A cursor represents an ordered position in `(start_at, id)`. Every request rechecks visibility. Read one extra parent row to detect continuation and hydrate at most 100 meetings per page. For time filters the eight-hour database constraint gives a safe lower bound on indexed start times. Keep the exact end-time comparison for meetings that span the left edge. Reader policies first match the caller’s own membership and avoid repeated function calls for that row.

## 16 · Recheck deadlines after database waits

An upcoming meeting can begin while a request waits for a participant lock, an index entry or its audit write. Recheck the old and proposed starts after the final awaited statement and before leaving the transaction. A late rejection rolls back the mutation, operation snapshot and success audit together. A verified replay of a previous commit returns its original snapshot even after the start. The check cannot guarantee the physical time of the final commit or response delivery.

## 17 · Keep the version that the user saw

A clock-only change uses the selected meeting's local date. A second client can change that date between the list and the edit. Preserve the version from a full meeting, unique calendar entry or committed result. The runtime compares it before an automatic edit. The scheduler checks the precondition again inside its transaction. Roster and history reads can preserve the version of the same meeting but cannot silently refresh it. A direct change from an ID-only selection needs a preview. An incomplete move from an ID-only selection shows the current meeting with the clarification.

## 18 · Separate committed changes from access traffic in the history index

The appointment history query requests the newest committed changes and excludes operational events. An index on appointment and version alone requires filtering reads of the same version. Revision 0005 inserts status into the index before version. This lets the bound query seek directly to the committed range and scan it backwards. The extra indexed column adds write and storage cost. The migration replaces the old index and can block writes during the build.

## 19 · Bound live readiness traffic

Concurrent readiness probes can share one model catalog request and reuse a successful match for 60 seconds per agent process. A changed model, credential, endpoint or inference setting invalidates the previous result. A failure is eligible for retry on the next probe. An outage immediately after success may take up to a minute to become visible on the readiness endpoint. The separate live smoke measures actual inference.

## 20 · Separate preview inputs from the scheduling contract

The live planner can supply guest names in one response. The adapter converts them to MCP directory calls. The policy layer compares verified IDs against the request before any preview. A successful availability check for all resolved guests can bind its exact window and roster for the next proposal. The model can then supply just a title. All scheduling arguments still pass through discovery, schema validation and authorization. A model can still misunderstand unfamiliar phrasing, so live writes require explicit approval.

## 21 · Renew short leases while a turn is active

The agent renews ownership every five seconds using a 15-second database deadline. Renewal, logging and checkpointing share a per-turn lock. Each checks ownership in a short transaction using the database clock after taking the row lock. The extra database traffic reduces the wait for recovery when a worker dies. A pause lasting beyond the deadline can interrupt a healthy worker. After expiry, the maintenance worker or the next authenticated message can recover the existing turn. Neither resubmits the write.

## 22 · Bound shared state and retain replay keys

Replicas reserve one request at a time in an actor-scoped row using a PostgreSQL conflict update. The row keeps only the last 60 or 600 timestamps according to the service. Admission adds one transaction to authenticated requests. PostgreSQL serializes updates to a single budget row. Each process queues competing updates for that actor before borrowing connections. Only admission runs under the lock. A timeout returns 503 because the charge may have committed. Other database failures temporarily leave processes with local enforcement. This preserves service during a writer outage while weakening aggregate limits.

Retention uses bounded operator-selected batches. Expiring only the result preserves the evidence needed to reject a second execution with the same operation key. Application roles cannot prune history. A successful dry run gives an upper bound for one batch at that moment. The apply step selects eligible rows again and skips locks.

## 23 · Retain evidence until the conversation reply commits

The scheduler transaction and the conversation transaction can finish independently. The runtime writes a verified result into private, actor-scoped conversation storage while appending the public summary. A worker that sees a valid receipt can reconstruct the reply and clear the checkpoint without retaining a bearer token. If storage fails before this receipt exists, an authenticated MCP lookup is still necessary. An unverifiable result cannot justify reporting success.

The cost is a temporary second copy of the appointment and additional database work on each verified change. The receipt can include the title and roster, so it must share conversation privacy controls and stay out of the activity log.

## 24 · Separate operator identities from public samples

Each installation has one active directory. Explicit configuration requires distinct UUIDv4 identities so a sample user cannot acquire a managed account’s history. Removed accounts lose access after rollout. Keeping the database rows preserves the identity referenced by old meetings and audits. A generation change invalidates all outstanding tokens for that account once every replica has adopted the new directory. Operators must prevent access to stale deployments. This design suits a small controlled workspace. It does not provide self-service registration or instant distributed revocation.

## 25 · Verify the public demo independently

The public workflow uses anonymous requests and temporary browser profiles. It can test assets, expected authentication failures, the sample assistant and the simulated integration without storing a signing key. Authenticated MCP and agent changes remain a separate operator test with traceable synthetic appointments.

The HTML shell is small and served fresh. Two releases can have identical sizes and deployment timestamps even when their bundle URLs change. The server ignores previous validators for the shell and retains immutable caching for the content-hashed assets.
