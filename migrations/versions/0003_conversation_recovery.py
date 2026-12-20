"""Bind confirmations to their preview and checkpoint unacknowledged MCP writes."""

from alembic import op

revision = "0003"
down_revision = "0002"


def upgrade() -> None:
    op.execute("""
        ALTER TABLE turns ADD COLUMN proposal_id uuid, ADD COLUMN reply_to_proposal uuid;
        ALTER TABLE conversations ADD COLUMN in_flight jsonb;
        -- Legacy previews had no binding. Never authorize them after an upgrade.
        UPDATE conversations SET state = state - 'pending_action' WHERE state ? 'pending_action';
        GRANT SELECT ON alembic_version TO reader, writer, agent;
    """)


def downgrade() -> None:
    op.execute("""
        REVOKE SELECT ON alembic_version FROM reader, writer, agent;
        UPDATE conversations SET state = state - 'pending_action' WHERE state ? 'pending_action';
        ALTER TABLE conversations DROP COLUMN in_flight;
        ALTER TABLE turns DROP COLUMN proposal_id, DROP COLUMN reply_to_proposal;
    """)
