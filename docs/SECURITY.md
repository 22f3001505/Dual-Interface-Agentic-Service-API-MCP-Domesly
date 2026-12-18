# Security and threat model

Domesly runs on a trusted developer machine with a closed synthetic directory. The sensitive assets are user credentials, appointment contents, participant availability, private conversations, action histories and database integrity. Treat callers, model output and stored text as untrusted. The local Docker administrator and migration job are trusted.

## Controls and limits

| Threat | Enforcement | Remaining exposure |
|---|---|---|
| Caller impersonation | [JWT verification](../app/auth.py) pins EdDSA and verifies expiry, issue time, issuer, audience and registered subject. Client-supplied actor fields are rejected. | A leaked bearer works until expiry. All four users are local demo identities. |
| Reading another calendar or conversation | PostgreSQL row-level security and service checks restrict appointment visibility, organizer writes, operation keys, history and conversations. | Registered users can look up names and check joint availability. An invitee can read a meeting and receives a forbidden response when attempting to edit it. |
| SQL injection | [Core statements](../app/repository.py) bind values. Search escapes wildcards. Tools accept domain fields. [Reader guard](../app/query_guard.py) parses compiled templates and rejects unexpected shapes. | Trusted application code sets the authenticated actor in each transaction. Direct possession of a service database credential permits changing that transaction setting. |
| Unsafe queries and credential misuse | A restricted role, explicit read-only transactions, table grants, no public schema creation and no SQL tool. The agent lacks scheduler credentials. | A compromised scheduler process has both scheduler roles. Migrations use the admin account on a private network. |
| Conflicting bookings and replay | GiST exclusion per participant, row locks, version checks, normalized request fingerprints and atomic result records. | Availability is a snapshot. Conflicts still need a different slot. Old keys return historical snapshots. |
| Prompt injection and invented tool results | Intersect discovery with local schemas, validate arguments and observations, reject invented targets, preview live changes, require confirmation for cancellation, and verify resulting state. | A model can misunderstand intent. Read previews carefully. Deterministic mode applies supported non-cancellation actions immediately. |
| Stale approvals | A five-minute proposal is consumed by the next turn. A changed meeting version prevents application of an old preview. Interrupted turns clear pending state. | A no-longer-free time can cause a confirmed booking to fail. |
| Resource exhaustion | 64 KiB body cap, 10 s body timeout, 4,000-character messages, bounded result pages and pools, step limits and per-process rate counters. | An outer gateway should limit unauthenticated traffic and coordinate quotas across replicas. |
| Sensitive logging | Access logs contain IDs, duration, status and error class. Scheduling and step logs contain selected fields and summaries. Uvicorn request logging is disabled. | Messages, titles, member IDs and verified snapshots remain in PostgreSQL. Operators with database access can see them. Avoid entering real secrets. |
| Untrusted origins | MCP checks Host and Origin. All published ports bind to IPv4 loopback. PostgreSQL has no published port. | The Compose network uses cleartext HTTP. Treat it as trusted, isolate it and terminate TLS before any remote access. |

## Database access

| Role | Scope |
|---|---|
| `admin` | PostgreSQL initialization and the one-shot Alembic job. No runtime receives this mount. |
| `reader` | Reads permitted calendar rows and visible committed history. Raw participant slots are inaccessible. A bounded database function returns only a joint availability boolean. The login defaults to read-only and the engine also requests read-only mode. |
| `writer` | Select scheduling rows, insert and revise appointments and operations, manage membership and reservations, append business events. No update or delete of business audit rows. |
| `agent` | Read and maintain conversation and turn records, append and inspect step records. Deleting an expired conversation cascades to its turns and steps. No appointment table access. |

Each runtime pool has five regular and three overflow connections, a five-second acquisition timeout, pre-ping and disposal on shutdown. Across two scheduler processes and the agent the configured application maximum is 40 connections. Per-login limit is 24. Runtime roles have five-second statement, two-second lock and ten-second idle-in-transaction timeouts. Each request acquires its own transaction. The actor setting is transaction-local and clears before a pooled connection handles another actor. Policies deny access to protected rows when no actor is set. A model call holds no database connection. See [row-level security](https://www.postgresql.org/docs/17/ddl-rowsecurity.html). See [PostgreSQL privileges](https://www.postgresql.org/docs/17/ddl-priv.html), [transaction access modes](https://www.postgresql.org/docs/17/sql-set-transaction.html) and [SQLAlchemy async engines](https://docs.sqlalchemy.org/en/20/orm/extensions/asyncio.html).

Only scheduler reads cross the AST guard. It requires a Core `Select`, converts driver placeholders to numbered parameters for parsing and inspects the PostgreSQL AST. A fixed, bound statement sets the actor before reads. The query guard rejects other raw SQL, multiple statements, nested selects, CTEs, locking clauses, unknown relations, stars, unsupported casts, unapproved functions and missing or oversized limits. Literal values from people or models never form the template. The highest internal limit is 2,100 rows to hydrate 100 appointments with 21 participants each. The public calendar limit is 100. Writes, agent memory operations and migration DDL have distinct trusted code paths. Unsafe reads are rejected before execution.

## Operational boundaries

- The protected endpoints limit each actor to 600 HTTP requests per minute per scheduling process and 60 on the agent. MCP handshakes count. These counters reset on restart.
- The database stores raw conversation messages and replies. Default expiry is 30 days of inactivity. Expired sessions are denied immediately. Creating a conversation purges up to 100 of that actor’s expired sessions. An idle deployment may retain expired rows until another creation. Business audit and operation snapshots have no automatic purge.
- REST schema failures and authentication failures are recorded in service logs. Scheduling attempts that reach the service produce persistent audit rows when storage is available. A successful mutation and its audit row commit together. Failed writes log in a fresh transaction. A database outage can prevent recording a failure, in which case the service emits an audit-unavailable event.
- Keep `.env`, tokens and Docker volumes private. The live provider receives selected messages, identifiers and observations. Only enable live mode for a trusted endpoint and approved data. No email or external calendar is contacted.
- Before a public release, provision individual identities and scoped tokens, encrypted transport and storage, backups with restore tests, distributed rate limits, off-host audit retention, credential rotation and monitored availability. Review data retention and third-party model processing. Run load, penetration and disaster recovery tests under the intended deployment configuration.
