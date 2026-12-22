# Security and threat model

The local deployment runs on a trusted developer machine with a closed directory. The default directory contains four synthetic users. The sensitive assets are user credentials, appointment contents, participant availability, private conversations, action histories and database integrity. Treat callers, model output and stored text as untrusted. The local Docker administrator and migration job are trusted.

For the public Vercel deployment, see [hosted credentials and deployment boundaries](HOSTED.md#deployment-boundaries). The resource and volume limits below describe Compose unless stated otherwise.

## Controls and limits

| Threat | Enforcement | Remaining exposure |
|---|---|---|
| Caller impersonation | [JWT verification](../app/auth.py) pins EdDSA and verifies expiry, issue time, maximum one-hour lifetime, issuer, audience, registered subject and account generation. Client-supplied actor fields are rejected. | A leaked bearer works until expiry or until every serving replica has loaded the new generation or removed the subject. |
| Reading another calendar or conversation | PostgreSQL row-level security and service checks restrict appointment visibility, organizer writes, operation keys, history and conversations. | Registered users can look up names and check joint availability. An invitee can read a meeting and receives a forbidden response when attempting to edit it. |
| SQL injection | [Core statements](../app/repository.py) bind values. Search escapes wildcards. Tools accept domain fields. [Reader guard](../app/query_guard.py) parses compiled templates and rejects unexpected shapes. | Trusted application code sets the authenticated actor in each transaction. Direct possession of a service database credential permits changing that transaction setting. |
| Unsafe queries and credential misuse | A restricted role, explicit read-only transactions, table grants, no public schema creation and no SQL tool. The agent lacks scheduler credentials. | A compromised scheduler process has both scheduler roles. Migrations use the admin account on a private network. |
| Conflicting bookings and replay | GiST exclusion per participant, row locks, version checks, normalized request fingerprints and atomic result records. | Availability is a snapshot. Conflicts still need a different slot. Old keys return historical snapshots. |
| Prompt injection and invented tool results | Intersect discovery with local schemas, validate arguments and observations, reject invented targets, preview live changes, require confirmation for cancellation, and verify resulting state. | A model can misunderstand intent. Read previews carefully. In demo mode, a complete booking, move or member instruction can take effect immediately. |
| Stale approvals and edits | Approval and decline must reference the current proposal ID. Its five minutes start when the agent saves the preview. A replay cannot extend it. Automatic edits check the version shown in chat. The scheduler checks again before applying the change. | A meeting changed in another client needs a fresh selection. A no-longer-free time can cause a confirmed booking to fail. |
| Resource exhaustion | 64 KiB request cap, 10 s body timeout, duplicate field checks, 4,000-character messages, 1 MiB identity-encoded model responses, bounded result pages and pools, step limits and shared per-actor rate counters with a local fallback. | An outer gateway should limit unauthenticated traffic and coordinate quotas across replicas. |
| Sensitive logging | Access logs contain IDs, method, route template, checked-out connections, duration, status and error class. Scheduling and step logs contain selected fields and summaries. Uvicorn request logging is disabled. | Messages, titles, member IDs and verified snapshots remain in PostgreSQL. Operators with database access can see them. Avoid entering real secrets. |
| Untrusted origins | MCP checks Host and Origin. All published ports bind to IPv4 loopback. PostgreSQL has no published port. | The Compose network uses cleartext HTTP. Treat it as trusted, isolate it and terminate TLS before any remote access. |

## Operator-managed accounts

Compose supports one workspace of 1–25 users per deployment. An unset or empty `DOMESLY_ACCOUNTS` selects the synthetic directory. An explicit JSON array replaces it. Invalid entries, duplicates and an empty array prevent startup. The API, MCP and agent services share the same directory. Only the bootstrap job signs tokens. There is no public signup, password login or automatic token renewal.

Create one UUIDv4 per account with `python -m uuid -u uuid4`. Save the directory in the private Compose `.env` file, replacing both example IDs. Use unique, case-insensitive handles beginning with an ASCII letter and containing up to 51 ASCII letters, apostrophes or hyphens. Supply an IANA timezone and a positive integer generation. Keep handles free of sensitive data because Compose environment values are visible to Docker administrators.

```dotenv
DOMESLY_ACCOUNTS='[{"id":"c401d76c-bf86-4da8-9623-f60144ca0e21","name":"Jules","timezone":"UTC","generation":1},{"id":"6ee2179e-e014-46d6-9da3-0de6cf0b5cf7","name":"Noah","timezone":"Europe/Berlin","generation":1}]'
```

```sh
docker compose up -d --build --wait
TOKEN="$(docker compose run --rm -T --no-deps bootstrap token Jules --ttl 900)"
curl --fail -H "Authorization: Bearer $TOKEN" http://127.0.0.1:8000/api/v1/workspace
unset TOKEN
```

The [migration job](../scripts/accounts.py) registers IDs transactionally. It accepts timezone changes and rejects reassignment of an existing ID to a different handle. Keep each ID bound to the same person for its entire lifetime. A token lasts 1–3,600 seconds and defaults to 3,600. Use a private channel to distribute it.

To revoke tokens, increment that user's generation and run `docker compose up -d --wait` again. To disable an account, remove it from the array and redeploy. If disabling the last account, stop the deployment. Clearing the setting would re-enable demo access. Retire old replicas and deployment URLs, then verify a previous token receives HTTP 401 and a fresh token works. Generations are configuration values. Rolling them back or re-adding a user with an old generation can restore an unexpired token. Protect the directory against stale configuration.

Removal blocks authentication, directory lookup, new invitations and availability requests for that ID. Existing meetings and records remain, including historical names. Arrange any cancellation or handover before disabling an organizer. Review retained conversations separately because automatic expiry cleanup iterates the active directory. The disposable test stack always uses synthetic users.

## Database access

| Role | Scope |
|---|---|
| `admin` | PostgreSQL initialization and the one-shot Alembic job. No runtime receives this mount. |
| `reader` | Reads permitted calendar rows and visible committed history. Raw participant slots are inaccessible. A bounded database function returns only a joint availability boolean. The login defaults to read-only and the engine also requests read-only mode. |
| `writer` | Select scheduling rows, insert and revise appointments and operations, manage membership and reservations, append business events and maintain REST and MCP quotas. No update or delete of business audit rows. |
| `agent` | Read and maintain conversation and turn records, append and inspect step records and maintain agent quotas. Deleting an expired conversation cascades to its turns and steps. No appointment table access. |

Runtime roles can read the Alembic revision. The agent reserves an empty checkpoint in private JSONB, replaces it with an authorized mutation before submission and clears it at terminal commit. A verified write also saves a private result snapshot until terminal commit. The snapshot and checkpoint stay out of public step records. Each scheduling pool permits five connections. The agent permits five regular and three overflow connections. All pools have a five-second acquisition timeout, pre-ping and disposal on shutdown. The default topology allows up to 28 application connections, or 56 with two replicas each. Per-login limit is 24. Runtime roles have five-second statement, two-second lock and ten-second idle-in-transaction timeouts. Each request acquires its own transaction. The actor setting is transaction-local and clears before a pooled connection handles another actor. Policies deny access to protected rows when no actor is set. A model call holds no database connection. See [row-level security](https://www.postgresql.org/docs/17/ddl-rowsecurity.html). See [PostgreSQL privileges](https://www.postgresql.org/docs/17/ddl-priv.html), [transaction access modes](https://www.postgresql.org/docs/17/sql-set-transaction.html) and [SQLAlchemy async engines](https://docs.sqlalchemy.org/en/20/orm/extensions/asyncio.html).

Only scheduler reads cross the AST guard. It requires a Core `Select`, converts driver placeholders to numbered parameters for parsing and inspects the PostgreSQL AST. Two fixed driver statements are allowed. One binds the actor before reads and the other checks the reader’s database capabilities with fixed role and revision parameters. The query guard rejects other raw SQL, multiple statements, nested selects, CTEs, locking clauses, unknown relations, stars, unsupported casts, unapproved functions and missing or oversized limits. Literal values from people or models never form the template. The highest internal limit is 2,100 rows to hydrate 100 appointments with 21 participants each. The public calendar limit is 100. Writes, agent memory operations and migration DDL have distinct trusted code paths. Unsafe reads are rejected before execution.

## Operational boundaries

- Each actor gets 600 HTTP requests on REST, 600 on MCP and 60 on the agent per rolling minute across replicas. MCP handshakes count. The writer and agent roles update actor-scoped budget rows under row policies. Data survives a process restart. Within a process, requests for the same identity queue before taking a database connection for admission. A shared-counter timeout of 500 ms, a pool timeout or a total admission wait exceeding three seconds returns 503 before dispatch. Other database or I/O failures trigger a local rolling window and `local_quota=true`. The aggregate limit can be exceeded while replicas use separate emergency windows.
- The database stores raw conversation messages and replies. Default expiry is 30 days of inactivity. Expired sessions are denied immediately. Creating a conversation purges up to 100 of that actor’s expired sessions. An agent maintenance task also purges up to 100 expired sessions per registered user at startup and hourly. It skips locked rows. Large backlogs and outages can delay physical deletion. Business retention requires a separate operator decision. See below.
- REST schema failures and authentication failures are recorded in service logs. Scheduling attempts that reach the service produce persistent audit rows when storage is available. A successful mutation and its audit row commit together. Failed writes and successful reads attempt to record the outcome in a fresh transaction with a 500 ms budget. If that insert fails, the service tries to save sanitized metadata in a local volume for up to one second and logs `audit_unavailable` with the outcome. A scheduling read returns its data only after PostgreSQL or the queue acknowledges the event. Otherwise it returns HTTP 503 with no private result. Rejections retain their original error. Each scheduler service shares one volume among its same-host replicas. Each volume can hold 10,000 pending records, including malformed records quarantined for inspection. The worker processes up to 64 at a time, polls every two seconds while idle and backs off up to 30 seconds on error. The queue is local to one host. Destroying its volume can lose events that have yet to replay. An unsuccessful attempt can go unrecorded while both stores are unavailable. Monitor `audit_queue_retry`, `audit_queue_quarantined`, `audit_queue_drained` and failures with `queue=full` or `queue=unavailable`.
- Keep `.env`, tokens and Docker volumes private. The live provider receives selected messages, identifiers and observations. Only enable live mode for a trusted endpoint and approved data. No email or external calendar is contacted.
- Before a public release, provision individual identities and scoped tokens, encrypted transport and storage, backups with restore tests, upstream admission controls, off-host audit retention, credential rotation and monitored availability. Review data retention and third-party model processing. Run load, penetration and disaster recovery tests under the intended deployment configuration.

## Operator retention

The default deployment keeps business records until an operator selects a retention period. Review the data policy and backup requirements first. Use the migration job on the current revision to preview one batch. The example keeps at least 90 days and considers at most 500 records from each table. The preview uses a read-only transaction.

```sh
docker compose run --rm --no-deps migrate python -m scripts.retention --days 90 --batch-size 500
```

Adding `--apply` to the command **permanently deletes** eligible audit rows, including change history, and clears eligible operation response snapshots in one transaction. Each pass skips locked rows. Repeat manually or schedule the command only after agreeing on retention and replay obligations. A zero count can reflect temporarily locked rows. Let pending audit queues drain before pruning. Delayed audit records keep their original timestamps and may become eligible on a subsequent pass.

Operation keys, actor IDs, tool names and request fingerprints stay reserved. A retry with the original arguments or a status lookup returns `operation_expired` (HTTP 410). Reuse with different arguments returns 409. Verify the current appointment before requesting a fresh change. Current calendar entries, memberships, Docker volumes, queued audits, backups and conversation expiry have separate lifecycles. This command does not erase those records.
