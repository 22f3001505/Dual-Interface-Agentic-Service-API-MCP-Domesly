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

## 7 · Keep reads available during an audit-writer failure

The reader completes its own scoped PostgreSQL transaction. Successful reads try to persist an audit record in a separate transaction with a 500 ms budget. On error or timeout the service returns the verified read result and emits an `audit_unavailable` event with the request ID. This accepts gaps in the durable read audit during an incident. Scheduling writes still commit with their audit records in the same transaction.

## 8 · Reuse MCP transport within each turn

Discovery and tool calls use one SDK session and one HTTP pool per actor and turn. A failed or timed-out transport is closed. Safe retries and post-write reconciliation open a new connection using the same actor, correlation ID and operation key. No session or token is shared across turns.
