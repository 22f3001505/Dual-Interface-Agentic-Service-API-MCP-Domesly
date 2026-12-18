"""Apply transaction-scoped row policies to scheduling and conversation data."""

from alembic import op

revision = "0002"
down_revision = "0001"


def upgrade() -> None:
    op.execute("""
        CREATE FUNCTION public.domesly_actor() RETURNS uuid
        LANGUAGE sql STABLE SET search_path = pg_catalog AS $$
            SELECT nullif(current_setting('domesly.actor_id', true), '')::uuid
        $$;
        CREATE FUNCTION public.domesly_organizes(meeting uuid) RETURNS boolean
        LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog AS $$
            SELECT EXISTS (
                SELECT 1 FROM public.appointments
                WHERE id = meeting AND organizer_id = public.domesly_actor()
            )
        $$;
        CREATE FUNCTION public.domesly_attends(meeting uuid) RETURNS boolean
        LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog AS $$
            SELECT EXISTS (
                SELECT 1 FROM public.appointment_members
                WHERE appointment_id = meeting AND user_id = public.domesly_actor()
            )
        $$;
        CREATE FUNCTION public.domesly_available(people uuid[], period_to_check tstzrange) RETURNS boolean
        LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog AS $$
            SELECT coalesce(
                public.domesly_actor() = ANY(people)
                AND cardinality(people) BETWEEN 1 AND 21
                AND NOT isempty(period_to_check)
                AND NOT lower_inf(period_to_check) AND NOT upper_inf(period_to_check)
                AND upper(period_to_check) - lower(period_to_check) <= interval '8 hours'
                AND NOT EXISTS (
                    SELECT 1 FROM public.participant_slots
                    WHERE user_id = ANY(people) AND period && period_to_check
                ), false
            )
        $$;
        REVOKE ALL ON FUNCTION public.domesly_actor(), public.domesly_organizes(uuid),
            public.domesly_attends(uuid), public.domesly_available(uuid[], tstzrange) FROM PUBLIC;
        GRANT EXECUTE ON FUNCTION public.domesly_actor() TO reader, writer, agent;
        GRANT EXECUTE ON FUNCTION public.domesly_organizes(uuid), public.domesly_attends(uuid)
            TO reader, writer;
        GRANT EXECUTE ON FUNCTION public.domesly_available(uuid[], tstzrange) TO reader;

        ALTER TABLE appointments ENABLE ROW LEVEL SECURITY;
        CREATE POLICY appointment_visibility ON appointments FOR SELECT TO reader, writer
            USING (organizer_id = public.domesly_actor() OR public.domesly_attends(id));
        CREATE POLICY appointment_create ON appointments FOR INSERT TO writer
            WITH CHECK (organizer_id = public.domesly_actor());
        CREATE POLICY appointment_update ON appointments FOR UPDATE TO writer
            USING (organizer_id = public.domesly_actor())
            WITH CHECK (organizer_id = public.domesly_actor());

        ALTER TABLE appointment_members ENABLE ROW LEVEL SECURITY;
        CREATE POLICY member_visibility ON appointment_members FOR SELECT TO reader, writer
            USING (public.domesly_organizes(appointment_id)
                OR public.domesly_attends(appointment_id));
        CREATE POLICY member_create ON appointment_members FOR INSERT TO writer
            WITH CHECK (public.domesly_organizes(appointment_id));
        CREATE POLICY member_update ON appointment_members FOR UPDATE TO writer
            USING (public.domesly_organizes(appointment_id) AND role <> 'organizer')
            WITH CHECK (public.domesly_organizes(appointment_id) AND role <> 'organizer');
        CREATE POLICY member_remove ON appointment_members FOR DELETE TO writer
            USING (public.domesly_organizes(appointment_id) AND role <> 'organizer');

        ALTER TABLE participant_slots ENABLE ROW LEVEL SECURITY;
        CREATE POLICY owner_slots ON participant_slots TO writer
            USING (public.domesly_organizes(appointment_id))
            WITH CHECK (public.domesly_organizes(appointment_id));
        REVOKE SELECT ON participant_slots FROM reader;

        ALTER TABLE operations ENABLE ROW LEVEL SECURITY;
        CREATE POLICY operation_owner ON operations TO reader, writer
            USING (actor_id = public.domesly_actor())
            WITH CHECK (actor_id = public.domesly_actor());

        ALTER TABLE audit_events ENABLE ROW LEVEL SECURITY;
        CREATE POLICY audit_visibility ON audit_events FOR SELECT TO reader
            USING (status = 'committed' AND (public.domesly_organizes(appointment_id)
                OR public.domesly_attends(appointment_id)));
        CREATE POLICY audit_record ON audit_events FOR INSERT TO writer
            WITH CHECK (actor_id = public.domesly_actor());

        ALTER TABLE conversations ENABLE ROW LEVEL SECURITY;
        CREATE POLICY conversation_owner ON conversations TO agent
            USING (actor_id = public.domesly_actor())
            WITH CHECK (actor_id = public.domesly_actor());
        ALTER TABLE turns ENABLE ROW LEVEL SECURITY;
        CREATE POLICY turn_owner ON turns TO agent
            USING (EXISTS (SELECT 1 FROM public.conversations WHERE id = conversation_id))
            WITH CHECK (EXISTS (SELECT 1 FROM public.conversations WHERE id = conversation_id));
        ALTER TABLE tool_runs ENABLE ROW LEVEL SECURITY;
        CREATE POLICY run_owner ON tool_runs TO agent
            USING (EXISTS (SELECT 1 FROM public.turns WHERE id = turn_id))
            WITH CHECK (EXISTS (SELECT 1 FROM public.turns WHERE id = turn_id));

        REVOKE UPDATE ON appointments, appointment_members, operations FROM writer;
        GRANT UPDATE (start_at, end_at, timezone, status, version) ON appointments TO writer;
        GRANT UPDATE (role) ON appointment_members TO writer;
        GRANT UPDATE (result) ON operations TO writer;
    """)


def downgrade() -> None:
    op.execute("""
        DROP POLICY appointment_visibility ON appointments;
        DROP POLICY appointment_create ON appointments;
        DROP POLICY appointment_update ON appointments;
        DROP POLICY member_visibility ON appointment_members;
        DROP POLICY member_create ON appointment_members;
        DROP POLICY member_update ON appointment_members;
        DROP POLICY member_remove ON appointment_members;
        DROP POLICY owner_slots ON participant_slots;
        DROP POLICY operation_owner ON operations;
        DROP POLICY audit_visibility ON audit_events;
        DROP POLICY audit_record ON audit_events;
        DROP POLICY conversation_owner ON conversations;
        DROP POLICY turn_owner ON turns;
        DROP POLICY run_owner ON tool_runs;

        ALTER TABLE appointments DISABLE ROW LEVEL SECURITY;
        ALTER TABLE appointment_members DISABLE ROW LEVEL SECURITY;
        ALTER TABLE participant_slots DISABLE ROW LEVEL SECURITY;
        ALTER TABLE operations DISABLE ROW LEVEL SECURITY;
        ALTER TABLE audit_events DISABLE ROW LEVEL SECURITY;
        ALTER TABLE conversations DISABLE ROW LEVEL SECURITY;
        ALTER TABLE turns DISABLE ROW LEVEL SECURITY;
        ALTER TABLE tool_runs DISABLE ROW LEVEL SECURITY;
        DROP FUNCTION public.domesly_organizes(uuid), public.domesly_attends(uuid),
            public.domesly_available(uuid[], tstzrange);
        DROP FUNCTION public.domesly_actor();
        GRANT SELECT ON participant_slots TO reader;
        REVOKE UPDATE (start_at,end_at,timezone,status,version) ON appointments FROM writer;
        REVOKE UPDATE (role) ON appointment_members FROM writer;
        REVOKE UPDATE (result) ON operations FROM writer;
        GRANT UPDATE ON appointments, appointment_members, operations TO writer;
    """)
