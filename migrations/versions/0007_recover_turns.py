"""Allow local recovery of abandoned turns with a verified result."""

from alembic import op
from sqlalchemy import Column, text
from sqlalchemy.dialects.postgresql import JSONB

revision = "0007"
down_revision = "0006"


def upgrade() -> None:
    op.add_column("conversations", Column("verified_result", JSONB, nullable=True))
    op.create_index(
        "active_leases_by_actor",
        "conversations",
        ["actor_id", "lease_until"],
        postgresql_where=text("active_turn IS NOT NULL"),
    )


def downgrade() -> None:
    op.drop_index("active_leases_by_actor", table_name="conversations")
    op.drop_column("conversations", "verified_result")
