"""Seek committed history without scanning reads and retries of the same meeting."""

from alembic import op

revision = "0005"
down_revision = "0004"


def upgrade() -> None:
    # A bound status can use the equality prefix even with a generic prepared plan.
    # Scan the remaining version key backwards to return the newest changes first.
    op.create_index(
        "events_by_appointment_status", "audit_events", ["appointment_id", "status", "version"]
    )
    op.drop_index("events_by_appointment", table_name="audit_events")


def downgrade() -> None:
    op.create_index("events_by_appointment", "audit_events", ["appointment_id", "version"])
    op.drop_index("events_by_appointment_status", table_name="audit_events")
