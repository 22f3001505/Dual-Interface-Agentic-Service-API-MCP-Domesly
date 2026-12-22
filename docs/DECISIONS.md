# Engineering decisions

The [architecture diagrams](ARCHITECTURE.md) show the service boundaries and request flow. These decisions explain how the implementation handles contention, partial failures and untrusted inputs.

## Service boundaries and contracts

REST and MCP share Pydantic contracts and `scheduling.execute`. FastAPI generates OpenAPI. The [MCP Python SDK](https://github.com/modelcontextprotocol/python-sdk/tree/v1.x) handles discovery, JSON Schema and invocation. Contract tests target SDK 1.30.0 and [Streamable HTTP 2025-11-25](https://modelcontextprotocol.io/specification/2025-11-25/basic/transports). Run them before upgrading either side.

Compose builds one image through `bootstrap` and starts REST, MCP and the agent separately. REST stays available during planner outages. Each process needs its own connection budget. The agent has no scheduler table privileges and releases database connections before network calls. Discovery and tool calls share one MCP session and HTTP pool per actor and turn. After a transport failure, a safe retry or reconciliation opens a new connection with the same actor, correlation ID and operation key.

Each MCP process builds tool definitions and Pydantic validators once. Discovery returns a deep copy to isolate callers. The adapter checks the response envelope and validates successful outputs before serializing both text and structured content. Contract tests check both encodings against the advertised schema, saving a full schema traversal on each request.

HTTP handling rejects ambiguous headers, repeated scalar parameters, duplicate decoded JSON keys and unknown fields. The extra parsing pass is bounded by a 64 KiB body limit. Cancellation accepts `{}` but rejects misspelled or non-integer version preconditions.

## Query safety and read performance

[SQLAlchemy Core](https://docs.sqlalchemy.org/en/20/core/sqlelement.html) binds parameters and exposes transaction boundaries. [Psycopg](https://www.psycopg.org/psycopg3/docs/basic/params.html) provides async connections. The read guard uses [pglast](https://pglast.readthedocs.io/en/latest/) to inspect PostgreSQL operators and casts directly. This adds a native dependency. Tests cover the parser tree and driver placeholders. [Database grants, timeouts and row limits](SECURITY.md#database-access) apply independently.

Repeatable reads keep appointment and member queries consistent. Writes use read committed so a worker waiting on a duplicate key can see the winner on its next statement.

Calendar pages seek by `(start_at, id)` and recheck visibility each time. One extra parent row signals continuation. Each page loads members for at most 100 meetings. The eight-hour duration constraint bounds the indexed start-time search. An exact end-time check retains meetings crossing the left edge of the requested window. Reader policies check the caller’s own membership first to avoid repeated function calls.

Migration `0005` puts status before version in the history index. Reverse scans can seek directly to committed changes and skip access events. The extra column costs space and write work, and replacing the index can block writes.

## Concurrent scheduling

Availability can change before booking. A PostgreSQL GiST exclusion constraint rejects overlapping half-open time ranges for the same attendee across organizers and processes. One active reservation per attendee costs extra writes but makes cancellation and member removal explicit. A reschedule locks the parent and cascades the new times through a composite foreign key.

To reduce deadlocks, writers acquire transaction-scoped advisory locks in sorted order for affected participants and UTC dates, including both windows of a move. A midnight end excludes the next day. Keys combine a 40-bit UUID prefix with a 22-bit date ordinal. Collisions and disjoint slots on the same day can cause extra waiting. The exclusion constraint uses full UUIDs and exact times. A deadlock returns a retryable service error, while an overlap returns a scheduling conflict.

The scheduler checks `expected_version` under the row lock and increments the version on success. Direct clients can omit the precondition. The agent supplies it for existing meetings. After the last database wait, the writer rechecks the original and proposed starts. A late failure rolls back the change, operation record and audit event together. The check cannot guarantee when the physical commit or response will arrive.

## Planning and approval

The [demo and live planners](AGENT.md) share a runtime. It authorizes discovered tools, validates arguments and renders replies from verified results. The demo grammar limits phrasing. Live planning accepts broader language, with explicit approval for every write.

The planner can supply names privately. MCP directory lookups resolve them to IDs. A complete availability result can supply the exact roster and window for a title-only proposal. The runtime checks both again if they change. A missing resolved guest gets one correction within the step budget, then a clarification. This can add a turn when an omission was intentional.

The agent preserves the version the user saw in a meeting, unique calendar entry or committed result. A roster or history read cannot silently refresh it. This protects a clock-only move if another client changes the date. An ID-only edit requires review. An incomplete move shows the current meeting with the clarification.

A random proposal ID binds each decision to a specific preview. The runtime checks it under the conversation lock before reserving a turn. A delayed decision for a replaced or consumed preview returns a conflict. An identical retry of a completed decision with the original key returns its saved reply.

## Idempotency and crash recovery

Operation keys are scoped to the actor. The fingerprint includes the tool, defaulted arguments, sorted guest IDs and UTC instants. Replays return the original snapshot even after later edits or the start time. Fetch the meeting for current data. A confirmed rollback leaves the key available. The conversation ID and message key determine the turn ID, which determines the single allowed mutation ID.

A PostgreSQL lease serializes turns without a separate cache. Competing messages receive HTTP 409. Renewal, logging and checkpointing share a per-turn lock and check ownership against the database clock under a row lock. Renewing every five seconds adds traffic but limits recovery delay. A pause beyond 15 seconds can interrupt a healthy worker.

The scheduler and agent commit separately. The agent saves a private checkpoint before submission and a verified receipt alongside the public step summary. It commits the reply, state, terminal step and lease release together. The temporary receipt duplicates sensitive appointment data, so it stays in actor-scoped conversation storage and out of the activity log.

After expiry, a worker or the next authenticated message can take ownership. An explicitly empty checkpoint proves no write was staged. A valid receipt restores the reply without storing a token. Otherwise, an authenticated worker checks the operation through MCP against the staged request. A missing result can mean another transaction is still running. Unverified writes and legacy turns with a null checkpoint remain uncertain. The agent never automatically resubmits a write. See [recovery and limits](AGENT.md#bounds-and-recovery).

## Identity, auditing and retention

Only the operator job holds the Ed25519 signing key. Short-lived tokens map to registered accounts in one active directory. Separate UUIDv4 identities keep managed users from inheriting sample history. Removing an account preserves historical references. Changing its generation invalidates outstanding tokens once every replica updates. Operators must block stale deployments. The operator can mint any demo identity, so public use needs trusted identity provisioning, scoped authorization, TLS, rotation and a deployment-specific MCP authorization flow.

Writes and their success audits commit together. A successful read needs a separate audit acknowledgment from PostgreSQL within 500 ms or the volume-backed queue within a further second. If both fail, the service withholds the result and returns 503. Existing errors keep their status. Queue recovery deduplicates by event UUID. This trades read availability for a durable audit record.

Only operators can run [retention](SECURITY.md#operator-retention). A dry run estimates one bounded batch. Apply selects eligible rows again and skips locked rows. Expiring snapshots while retaining operation keys prevents duplicate execution after data removal.

## Traffic limits and deployment checks

Each authenticated request reserves capacity through a PostgreSQL upsert. Each actor has a rolling one-minute budget of 60 requests to the agent and 600 each to REST and MCP. Each budget row stores at most that many timestamps. A process queues competing updates for the same actor before pool checkout and releases the lock after admission. This costs a transaction per request. A timeout returns 503 because the charge may have committed. Other storage failures fall back to local enforcement, weakening aggregate limits across replicas.

Readiness probes run concurrently under a three-second deadline. The scheduler checks both database roles. Only the live agent checks the model catalog. Concurrent probes share a request and cache success for 60 seconds per process. Configuration changes invalidate the cache and failed checks retry on the next probe. A fresh outage can remain hidden for a minute. The [live smoke test](AGENT.md#verify-with-ollama) exercises inference.

[Public checks](HOSTED.md#public-checks) use temporary browser profiles to verify assets, authentication boundaries, the sample assistant and the simulated integration without a signing key. Authenticated tests use traceable synthetic appointments. The server ignores cache validators for HTML because releases can share sizes and timestamps while referencing different bundles. Content-hashed assets retain immutable caching.
