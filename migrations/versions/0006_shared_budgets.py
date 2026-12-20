"""Share request limits across workers and bound operator retention scans."""

from alembic import op
from sqlalchemy import text

revision = "0006"
down_revision = "0005"


def upgrade() -> None:
    op.execute("""
        CREATE TABLE request_budgets (
            actor_id uuid NOT NULL REFERENCES users(id),
            service text NOT NULL CHECK (service IN ('api','mcp','agent')),
            hits timestamptz[] NOT NULL CHECK (cardinality(hits) BETWEEN 1 AND 600),
            PRIMARY KEY(actor_id, service)
        );
        ALTER TABLE request_budgets ENABLE ROW LEVEL SECURITY;
        CREATE POLICY scheduler_budget ON request_budgets TO writer
            USING (actor_id = public.domesly_actor() AND service IN ('api','mcp'));
        CREATE POLICY agent_budget ON request_budgets TO agent
            USING (actor_id = public.domesly_actor() AND service = 'agent');
        GRANT SELECT, INSERT, UPDATE(hits) ON request_budgets TO writer, agent;
    """)
    op.create_index("audit_retention", "audit_events", ["created_at", "id"])
    op.create_index(
        "snapshot_retention",
        "operations",
        ["created_at", "actor_id", "operation_id"],
        postgresql_where=text("result IS NOT NULL"),
    )


def downgrade() -> None:
    op.drop_index("snapshot_retention", table_name="operations")
    op.drop_index("audit_retention", table_name="audit_events")
    op.drop_table("request_budgets")
