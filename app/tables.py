"""PostgreSQL scheduling schema. Only migrations create or change these objects."""

from sqlalchemy import (
    UUID,
    CheckConstraint,
    Column,
    Computed,
    DateTime,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    Integer,
    MetaData,
    String,
    Table,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB, TSTZRANGE, ExcludeConstraint

metadata = MetaData()
instant = DateTime(timezone=True)

users = Table(
    "users",
    metadata,
    Column("id", UUID, primary_key=True),
    Column("name", String(80), nullable=False),
    Column("timezone", String(64), nullable=False),
)

appointments = Table(
    "appointments",
    metadata,
    Column("id", UUID, primary_key=True),
    Column("organizer_id", UUID, ForeignKey("users.id"), nullable=False),
    Column("title", String(160), nullable=False),
    Column("start_at", instant, nullable=False),
    Column("end_at", instant, nullable=False),
    Column("timezone", String(64), nullable=False),
    Column("status", String(16), nullable=False, server_default="scheduled"),
    Column("version", Integer, nullable=False, server_default="1"),
    CheckConstraint("status IN ('scheduled', 'cancelled')"),
    CheckConstraint("version >= 1 AND length(btrim(title)) >= 1"),
    CheckConstraint("end_at - start_at BETWEEN interval '5 minutes' AND interval '8 hours'"),
    UniqueConstraint("id", "start_at", "end_at"),
    Index("appointments_by_start", "start_at", "id"),
)

appointment_members = Table(
    "appointment_members",
    metadata,
    Column("appointment_id", UUID, ForeignKey("appointments.id"), primary_key=True),
    Column("user_id", UUID, ForeignKey("users.id"), primary_key=True),
    Column("role", String(16), nullable=False),
    CheckConstraint("role IN ('organizer', 'required', 'optional')"),
    Index("members_by_user", "user_id", "appointment_id"),
    Index(
        "one_organizer", "appointment_id", unique=True, postgresql_where=text("role='organizer'")
    ),
)

# A slot cannot drift from its parent appointment or outlive its membership.
# Changing the schedule cascades to every attendee, including the organizer.
participant_slots = Table(
    "participant_slots",
    metadata,
    Column("appointment_id", UUID, primary_key=True),
    Column("user_id", UUID, primary_key=True),
    Column("start_at", instant, nullable=False),
    Column("end_at", instant, nullable=False),
    Column("period", TSTZRANGE, Computed("tstzrange(start_at, end_at, '[)')", persisted=True)),
    ForeignKeyConstraint(
        ["appointment_id", "user_id"],
        ["appointment_members.appointment_id", "appointment_members.user_id"],
        ondelete="CASCADE",
    ),
    ForeignKeyConstraint(
        ["appointment_id", "start_at", "end_at"],
        ["appointments.id", "appointments.start_at", "appointments.end_at"],
        onupdate="CASCADE",
    ),
    ExcludeConstraint(
        ("user_id", "="), ("period", "&&"), name="prevent_double_booking", using="gist"
    ),
)

operations = Table(
    "operations",
    metadata,
    Column("actor_id", UUID, ForeignKey("users.id"), primary_key=True),
    Column("operation_id", UUID, primary_key=True),
    Column("tool", String(64), nullable=False),
    Column("fingerprint", String(64), nullable=False),
    Column("result", JSONB),
    Column("created_at", instant, nullable=False, server_default=func.now()),
)

audit_events = Table(
    "audit_events",
    metadata,
    Column("id", UUID, primary_key=True),
    Column("created_at", instant, nullable=False, server_default=func.clock_timestamp()),
    Column("request_id", UUID, nullable=False),
    Column("correlation_id", UUID, nullable=False),
    Column("conversation_id", UUID),
    Column("actor_id", UUID, nullable=False),
    Column("source", String(12), nullable=False),
    Column("tool", String(64), nullable=False),
    Column("operation_id", UUID),
    Column("appointment_id", UUID),
    Column("version", Integer),
    Column("status", String(16), nullable=False),
    Column("error_code", String(64)),
    Column("duration_ms", Integer, nullable=False),
    Column("changes", JSONB, nullable=False),
    Index("events_by_appointment_status", "appointment_id", "status", "version"),
    Index("events_by_trace", "correlation_id"),
)
