"""Fixed, side-effect-free readiness probes. A successful connection alone is insufficient."""

SCHEMA_VERSION = "0007"

# PostgreSQL treats a comma-separated privilege list as ANY, so test each
# required grant separately. Column-scoped UPDATE is intentional.
_COMMON = """
SELECT current_user = %(role)s
    AND (SELECT rolcanlogin FROM pg_catalog.pg_roles WHERE rolname = current_user)
    AND (SELECT version_num FROM public.alembic_version) = %(revision)s
    AND pg_catalog.has_function_privilege('public.domesly_actor()', 'EXECUTE')
    AND pg_catalog.has_schema_privilege('public', 'USAGE')
"""
_SCHEDULER = """
    AND pg_catalog.has_table_privilege('public.users', 'SELECT')
    AND pg_catalog.has_table_privilege('public.appointments', 'SELECT')
    AND pg_catalog.has_table_privilege('public.appointment_members', 'SELECT')
    AND pg_catalog.has_table_privilege('public.operations', 'SELECT')
    AND pg_catalog.has_function_privilege('public.domesly_attends(uuid)', 'EXECUTE')
    AND pg_catalog.has_function_privilege('public.domesly_organizes(uuid)', 'EXECUTE')
    AND pg_catalog.row_security_active('public.appointments')
    AND pg_catalog.row_security_active('public.appointment_members')
    AND pg_catalog.row_security_active('public.operations')
    AND pg_catalog.row_security_active('public.audit_events')
"""
READER_PROBE = (
    _COMMON
    + _SCHEDULER
    + """
    AND pg_catalog.current_setting('transaction_read_only') = 'on'
    AND pg_catalog.has_table_privilege('public.audit_events', 'SELECT')
    AND pg_catalog.has_function_privilege('public.domesly_available(uuid[],tstzrange)', 'EXECUTE')
"""
)
_BUDGET = """
    AND pg_catalog.row_security_active('public.request_budgets')
    AND pg_catalog.has_table_privilege('public.request_budgets', 'SELECT')
    AND pg_catalog.has_table_privilege('public.request_budgets', 'INSERT')
    AND pg_catalog.has_column_privilege('public.request_budgets', 'hits', 'UPDATE')
"""
WRITER_PROBE = (
    _COMMON
    + _BUDGET
    + _SCHEDULER
    + """
    AND pg_catalog.current_setting('transaction_read_only') = 'off'
    AND pg_catalog.has_function_privilege('pg_catalog.pg_advisory_xact_lock(bigint)', 'EXECUTE')
    AND pg_catalog.has_table_privilege('public.appointments', 'INSERT')
    AND pg_catalog.has_column_privilege('public.appointments', 'version', 'UPDATE')
    AND pg_catalog.has_column_privilege('public.appointments', 'status', 'UPDATE')
    AND pg_catalog.has_column_privilege('public.appointments', 'timezone', 'UPDATE')
    AND pg_catalog.has_column_privilege('public.appointments', 'start_at', 'UPDATE')
    AND pg_catalog.has_column_privilege('public.appointments', 'end_at', 'UPDATE')
    AND pg_catalog.has_table_privilege('public.appointment_members', 'INSERT')
    AND pg_catalog.has_table_privilege('public.appointment_members', 'DELETE')
    AND pg_catalog.has_column_privilege('public.appointment_members', 'role', 'UPDATE')
    AND pg_catalog.row_security_active('public.participant_slots')
    AND pg_catalog.has_column_privilege('public.participant_slots','appointment_id','SELECT')
    AND pg_catalog.has_table_privilege('public.participant_slots', 'INSERT')
    AND pg_catalog.has_table_privilege('public.participant_slots', 'DELETE')
    AND pg_catalog.has_table_privilege('public.operations', 'INSERT')
    AND pg_catalog.has_column_privilege('public.operations', 'result', 'UPDATE')
    AND pg_catalog.has_table_privilege('public.audit_events', 'INSERT')
"""
)
AGENT_PROBE = (
    _COMMON
    + _BUDGET
    + """
    AND pg_catalog.current_setting('transaction_read_only') = 'off'
    AND pg_catalog.row_security_active('public.conversations')
    AND pg_catalog.row_security_active('public.turns')
    AND pg_catalog.row_security_active('public.tool_runs')
    AND pg_catalog.has_table_privilege('public.conversations', 'SELECT')
    AND pg_catalog.has_table_privilege('public.conversations', 'INSERT')
    AND pg_catalog.has_table_privilege('public.conversations', 'UPDATE')
    AND pg_catalog.has_table_privilege('public.conversations', 'DELETE')
    AND pg_catalog.has_table_privilege('public.turns', 'SELECT')
    AND pg_catalog.has_table_privilege('public.turns', 'INSERT')
    AND pg_catalog.has_table_privilege('public.turns', 'UPDATE')
    AND pg_catalog.has_table_privilege('public.tool_runs', 'SELECT')
    AND pg_catalog.has_table_privilege('public.tool_runs', 'INSERT')
"""
)
PROBES = {"reader": READER_PROBE, "writer": WRITER_PROBE, "agent": AGENT_PROBE}
