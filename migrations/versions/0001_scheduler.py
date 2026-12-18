"""Schedule, participants, idempotency, conversation memory and application roles."""

from pathlib import Path

from alembic import op
from psycopg import sql
from sqlalchemy import text

from app.identity import SECRETS

revision = "0001"
down_revision = None


def upgrade() -> None:
    conn = op.get_bind()
    op.execute("CREATE EXTENSION IF NOT EXISTS btree_gist")
    op.execute("REVOKE ALL ON DATABASE domesly FROM PUBLIC")
    op.execute("REVOKE ALL ON SCHEMA public FROM PUBLIC")
    for role in ("writer", "reader", "agent"):
        if not conn.scalar(text("SELECT 1 FROM pg_roles WHERE rolname = :name"), {"name": role}):
            # PostgreSQL utility statements cannot bind role names or passwords.
            # Both are generated locally. Use psycopg's composable SQL quoting.
            statement = sql.SQL("CREATE ROLE {} LOGIN PASSWORD {} CONNECTION LIMIT 24").format(
                sql.Identifier(role), sql.Literal((SECRETS / role / "password").read_text().strip())
            )
            with conn.connection.driver_connection.cursor() as cur:
                cur.execute(statement)
        for setting in (
            "statement_timeout = '5s'",
            "lock_timeout = '2s'",
            "idle_in_transaction_session_timeout = '10s'",
            "search_path = pg_catalog, public",
        ):
            op.execute(f"ALTER ROLE {role} SET {setting}")
    op.execute("ALTER ROLE reader SET default_transaction_read_only = on")
    op.execute("GRANT CONNECT ON DATABASE domesly TO reader, writer, agent")
    op.execute("GRANT USAGE ON SCHEMA public TO reader, writer, agent")

    # The frozen baseline must survive future changes to application models.
    schema = Path(__file__).with_name("0001_schema.sql").read_text()
    conn.exec_driver_sql(schema)
    op.execute(
        "GRANT SELECT ON users, appointments, appointment_members, participant_slots, operations TO reader, writer"
    )
    op.execute("GRANT SELECT ON audit_events TO reader")
    op.execute("GRANT INSERT ON audit_events TO writer")
    op.execute("GRANT INSERT, UPDATE ON appointments, operations TO writer")
    op.execute("GRANT INSERT, UPDATE, DELETE ON appointment_members TO writer")
    op.execute("GRANT INSERT, DELETE ON participant_slots TO writer")
    op.execute("GRANT SELECT, INSERT, UPDATE, DELETE ON conversations TO agent")
    op.execute("GRANT SELECT, INSERT, UPDATE ON turns TO agent")
    op.execute("GRANT SELECT, INSERT ON tool_runs TO agent")


def downgrade() -> None:
    op.execute(
        "DROP TABLE tool_runs, turns, conversations, participant_slots, "
        "appointment_members, operations, audit_events, appointments, users"
    )
