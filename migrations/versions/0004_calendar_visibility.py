"""Use indexed membership checks for calendar visibility."""

from alembic import op

revision = "0004"
down_revision = "0003"


def upgrade() -> None:
    # Actor identity is constant within a statement. A caller's own membership
    # row proves attendance without another lookup. The two definer functions
    # still authorize access to fellow members without recursive policies.
    op.execute("""
        ALTER POLICY member_visibility ON appointment_members USING (
            user_id = (SELECT public.domesly_actor())
            OR public.domesly_attends(appointment_id)
            OR public.domesly_organizes(appointment_id)
        );
        ALTER POLICY appointment_visibility ON appointments USING (
            organizer_id = (SELECT public.domesly_actor())
            OR EXISTS (
                SELECT 1 FROM public.appointment_members
                WHERE appointment_id = appointments.id
                    AND user_id = (SELECT public.domesly_actor())
            )
        );
    """)


def downgrade() -> None:
    op.execute("""
        ALTER POLICY appointment_visibility ON appointments USING (
            organizer_id = public.domesly_actor() OR public.domesly_attends(id)
        );
        ALTER POLICY member_visibility ON appointment_members USING (
            public.domesly_organizes(appointment_id) OR public.domesly_attends(appointment_id)
        );
    """)
