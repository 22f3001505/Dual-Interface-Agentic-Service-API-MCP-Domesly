# Dual Interface Agentic Service (API & MCP, (Domesly)) — Architecture

## Process boundaries

The deployed calendar has two data paths. In the sample workspace, [the browser assistant](../frontend/src/demoAssistant.ts) operates on local records and shows a warning if browser storage fails. In a connected session, the same controls send messages to the authenticated agent. The server checks the operator directory and per-account token generation at each interface. Only the migration process provisions directory records.

Single appointment reads join the record and its roster in a bounded statement under row-level security and verify the requesting member. Paginated reads fetch a page and batch its rosters. Mutations lock the parent before inspecting members.

One locked Python application image serves three processes. The REST and MCP adapters each call [`scheduling.execute`](../app/scheduling.py) inside their own process. The conversational service has its own [memory repository](../app/agent/memory.py). Its only path to appointment data is the MCP client.

```mermaid
flowchart TB
  C[HTTP caller] -->|Bearer · JSON| REST[FastAPI · 8000]
  D[Independent MCP client] -->|Streamable HTTP| MCP[MCP SDK · 8001]
  U[Natural language caller] -->|Bearer · messages| A[Agent API · 8002]
  A -->|list_tools and call_tool| MCP
  A <-->|live mode only| L[Chat Completions provider]
  A -->|agent role| M[(Conversation memory)]
  REST --> S[Shared scheduling service]
  MCP --> S
  S --> R[Core SELECTs · PostgreSQL AST guard]
  S --> W[Authorized mutations and audit inserts]
  R -->|reader| P[(Schedules and audit)]
  W -->|writer| P
  W -. read or rejection audit failed .-> Q[Volume-backed SQLite queue per service]
  Q -. retry by event ID .-> P
  subgraph PG[PostgreSQL 17 · private storage network]
    M
    P
  end
```

`bootstrap` generates role passwords and an Ed25519 key pair on first start. The networkless operator container keeps the private key. PostgreSQL accepts connections on a private Docker network. After its TCP health check succeeds, Alembic installs the schema, seed identities and grants. The API and MCP wait for migration success. The agent also waits for MCP readiness. See [Compose](../docker-compose.yml) and the [Compose startup order reference](https://docs.docker.com/compose/how-tos/startup-order/).

## Persistent model

See the [frozen baseline SQL](../migrations/versions/0001_schema.sql) for all columns and constraints and the [grant](../migrations/versions/0001_scheduler.py), [row isolation](../migrations/versions/0002_actor_isolation.py), [confirmation and recovery](../migrations/versions/0003_conversation_recovery.py), [indexed calendar visibility](../migrations/versions/0004_calendar_visibility.py), [appointment history](../migrations/versions/0005_appointment_history.py), [shared quotas and retention indexes](../migrations/versions/0006_shared_budgets.py) and [private result receipts](../migrations/versions/0007_recover_turns.py) migrations. The dotted edges below represent logical audit and identity links. They allow failed requests and synthetic references to remain auditable.

```mermaid
erDiagram
    USERS ||--o{ APPOINTMENTS : organizes
    USERS ||--o{ APPOINTMENT_MEMBERS : attends
    APPOINTMENTS ||--|{ APPOINTMENT_MEMBERS : contains
    APPOINTMENT_MEMBERS ||--o| PARTICIPANT_SLOTS : reserves
    APPOINTMENTS ||--o{ PARTICIPANT_SLOTS : sets_times
    USERS ||--o{ OPERATIONS : owns
    USERS ||--o{ REQUEST_BUDGETS : consumes
    REQUEST_BUDGETS {
        uuid actor_id PK,FK
        string service PK
        array hits
    }
    APPOINTMENTS |o..o{ AUDIT_EVENTS : relates_to
    USERS ||..o{ CONVERSATIONS : owns
    CONVERSATIONS ||--o{ TURNS : contains
    TURNS ||--o{ TOOL_RUNS : records
    CONVERSATIONS |o..o{ AUDIT_EVENTS : traces
    USERS {
        uuid id PK
        string name
        string timezone
    }
    APPOINTMENTS {
        uuid id PK
        uuid organizer_id FK
        timestamptz start_at
        timestamptz end_at
        string timezone
        string status
        int version
    }
    APPOINTMENT_MEMBERS {
        uuid appointment_id PK,FK
        uuid user_id PK,FK
        string role
    }
    PARTICIPANT_SLOTS {
        uuid appointment_id PK,FK
        uuid user_id PK,FK
        tstzrange period
    }
    OPERATIONS {
        uuid actor_id PK,FK
        uuid operation_id PK
        string fingerprint
        jsonb result
    }
    AUDIT_EVENTS {
        uuid id PK
        uuid appointment_id
        uuid correlation_id
        string tool
        string status
        jsonb changes
    }
    CONVERSATIONS {
        uuid id PK
        uuid actor_id
        jsonb state
        jsonb in_flight
        jsonb verified_result
        uuid active_turn
        timestamptz lease_until
        timestamptz expires_at
    }
    TURNS {
        uuid id PK
        uuid conversation_id FK
        text message
        text reply
        uuid proposal_id
        uuid reply_to_proposal
        string status
    }
    TOOL_RUNS {
        uuid turn_id PK,FK
        int step PK
        jsonb event
    }
```

A turn stores one user message and its reply. `state` stores the selected meeting ID, its observed version when available, and a clarification or pending proposal. A later edit checks that version against the current meeting. The [agent contracts](../app/agent/contracts.py) verify tool inputs and results for both ordinary calls and recovery. Trace steps belong to the turn. Operational audit rows use separate IDs and survive expiry of agent memory. The scheduler keeps the committed snapshot for every successful mutation under `(actor_id, operation_id)`.

## Booking through the agent

```mermaid
sequenceDiagram
    actor U as User
    participant A as Agent
    participant P as Planner
    participant M as MCP
    participant S as Scheduler
    participant DB as PostgreSQL
    U->>A: Book with Rahul tomorrow at 10
    A->>DB: Check owner, reserve turn, read recent context
    DB-->>A: Lease, state, history
    A->>M: Initialize and discover tools
    M-->>A: Names, schemas, annotations
    loop Bounded planning
        A->>P: Message, tool definitions, verified observations
        P-->>A: One proposed tool or clarification
        A->>M: Call find_users or check_availability
        M->>S: Validated tool and authenticated actor
        S->>DB: Bounded read and separate audit insert
        DB-->>S: Result
        S-->>M: Typed payload
        M-->>A: Structured observation
        A->>DB: Append sanitized step
    end
    opt Live changes, cancellations or resumed member changes
        A->>DB: Store exact proposal, version and expiry
        A-->>U: Preview
        U->>A: Yes with exact proposal ID in same conversation
        A->>DB: Reserve next turn and load proposal
    end
    A->>DB: Checkpoint the validated change under the active lease
    A->>M: book_appointment with derived operation ID
    M->>S: Revalidate identity, arguments and policy
    S->>DB: Claim key, insert meeting and slots, save result and event
    DB-->>S: Commit or reject conflict
    S-->>M: Outcome
    M-->>A: Structured tool result
    A->>DB: Save verified receipt with sanitized commit event
    A->>DB: Save reply, terminal event and reference, clear receipt and release lease
    A-->>U: Verified outcome
```

A planner never holds a database connection while waiting for an external tool or model. A 15-second lease serializes turns within one conversation. A background task uses a short transaction every five seconds to renew it within the turn budget. Renewal, checkpoints and finish operations are serialized for the current lease. After expiry, a row lock fences stale workers during local recovery. An authenticated recovery that needs MCP takes a new lease before releasing the lock.

The agent reserves `in_flight` as an empty JSON object. With no receipt, this proves that no write left the worker. Before submission the agent persists the validated change. When a result verifies, the agent saves the private `verified_result` and sanitized commit event atomically. The terminal transaction clears both fields. A timeout checks the durable step number and any receipt before recording the terminal event.

Each maintenance pass locks at most eight eligible abandoned conversations per actor with `SKIP LOCKED`. It closes interrupted planning and reconstructs replies for verified changes. If a receipt fails verification, the worker removes it from the queue and preserves valid intent. A staged change without a receipt needs a read-only MCP lookup on the next authenticated message. An unresolved operation or a legacy turn with no evidence closes as `unknown`. The scheduler and conversation store have separate commit boundaries. The operation ID links them if a response is lost.

## Concurrent requests and retries

```mermaid
sequenceDiagram
    participant R as REST
    participant M as MCP
    participant DB as PostgreSQL
    R->>DB: Lock sorted participant-days and insert slots for Alice and Rahul
    M->>DB: Wait on shared participant-day before reserving Sam and Rahul
    Note over DB: GiST exclusion enforces exact ranges
    R->>DB: Save operation, append audit event and commit
    DB-->>M: Overlapping range rejected
    M->>DB: Roll back and record rejection separately
    R->>DB: Retry same actor and operation ID
    DB-->>R: Original snapshot if fingerprint matches
```

Either contender may win. A participant has a half-open range `[start, end)`. A composite foreign key ties slot times to their appointment. On reschedule the new times cascade to all slots and PostgreSQL checks them in the same transaction. On member removal the corresponding slot cascades away. Cancellation releases all slots while retaining membership, history and a terminal `cancelled` record. A failed change rolls back the operation claim too. The [PostgreSQL range constraint documentation](https://www.postgresql.org/docs/17/rangetypes.html#RANGETYPES-CONSTRAINT) describes the underlying mechanism.

## Trace a request

An HTTP caller receives `X-Request-ID` and `X-Correlation-ID`. The agent forwards correlation and conversation IDs to MCP. Each MCP call has its own HTTP request ID. The agent stores its parent request ID with the turn. Use `GET /api/v1/conversations/{id}/runs` on port 8002 and `GET /api/v1/appointments/{id}/history` on port 8000. The first shows the actions considered and attempted. The second returns up to 100 committed changes per page. Pass `next_before_version` as the next `before_version` to select older changes without shifting pages when another client edits the meeting. Cross-reference both with `audit_events.correlation_id` for operator diagnostics.

## Async work and resource ownership

Compose runs one Uvicorn process per adapter. The HTTP concurrency ceilings are 100 each for REST and MCP and 50 for the agent. Concurrent requests use asynchronous I/O on the process event loop. The application has no per-request worker thread or global conversation lock. An asynchronous PostgreSQL upsert enforces the per-actor limit across replicas. Each actor and service has at most one bounded row. A short per-actor lock queues competing budget updates ahead of pool checkout and is released before request processing. A timeout rejects the request with 503. Other admission storage failures trigger the local window and a fallback log. Audit queue file operations run off the event loop. PostgreSQL constraints, row locks and leases arbitrate work across tasks and processes.

Each of the two API and two MCP processes in the replica test is limited to five reader and five writer connections. The combined maximum of 20 per role leaves four slots under each database role limit. Two agents can use up to 16 connections in total on the agent role. Recalculate the limits before adding workers.

An agent maintenance task sweeps expired sessions hourly in small, actor-scoped batches. Each database operation owns a short transaction from a role-specific pool. A page of appointments uses one bounded select plus a single batched membership query when there are results. The history path reads only the visible version before fetching events. It skips membership hydration. The agent releases its transaction before network calls, reuses the MCP session within a turn and uses a separate HTTP client for live planning. A fault can trigger a fresh MCP connection to reconcile a write. Compose gives services 100 seconds to stop. The agent has a 90-second graceful shutdown budget around a 60-second planning limit. Shutdown disposes the database engines.

The shared web factory accepts a service-specific readiness check. Independent probes run concurrently under a three-second deadline. Liveness remains independent of the database and planner. Tool contracts and their output validators are initialized once per MCP process. REST can start without importing the agent or MCP SDK. See [engineering decisions](DECISIONS.md) and [operational boundaries](SECURITY.md#operational-boundaries).
