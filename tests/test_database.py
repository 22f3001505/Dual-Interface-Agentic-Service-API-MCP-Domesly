"""Probe the actual migrated grants over the private Postgres container socket."""

import subprocess

import pytest

from app.capabilities import SCHEMA_VERSION

pytestmark = pytest.mark.integration


def sql(role: str, command: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [
            "docker",
            "compose",
            "exec",
            "-T",
            "postgres",
            "psql",
            "-XAtq",
            "-v",
            "ON_ERROR_STOP=1",
            "-U",
            role,
            "-d",
            "domesly",
            "-c",
            command,
        ],
        text=True,
        capture_output=True,
    )


def test_migrated_database_and_limits():
    result = sql("admin", "SELECT version_num FROM alembic_version")
    assert result.returncode == 0 and result.stdout.strip() == SCHEMA_VERSION
    result = sql(
        "reader",
        "SHOW transaction_read_only; SHOW statement_timeout; SHOW lock_timeout; SELECT count(*) FROM users;",
    )
    assert result.returncode == 0 and result.stdout.split() == ["on", "5s", "2s", "4"]
    result = sql("agent", "SELECT count(*) FROM conversations")
    assert result.returncode == 0


def test_history_index_can_seek_by_appointment_and_bound_status():
    result = sql(
        "admin",
        """
        SELECT indexdef FROM pg_indexes
        WHERE schemaname = 'public' AND tablename = 'audit_events'
          AND indexname IN ('events_by_appointment', 'events_by_appointment_status')
        """,
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == (
        "CREATE INDEX events_by_appointment_status ON public.audit_events "
        "USING btree (appointment_id, status, version)"
    )


@pytest.mark.parametrize(
    "role,query,error",
    [
        ("reader", "DELETE FROM appointments WHERE false", "read-only transaction"),
        (
            "reader",
            "SET TRANSACTION READ WRITE; DELETE FROM appointments WHERE false",
            "permission denied",
        ),
        ("reader", "SELECT id FROM conversations LIMIT 1", "permission denied"),
        ("agent", "UPDATE appointments SET title='test' WHERE false", "permission denied"),
        ("agent", "SELECT id FROM appointments LIMIT 1", "permission denied"),
        ("agent", "DELETE FROM tool_runs WHERE false", "permission denied"),
        ("writer", "DELETE FROM audit_events WHERE false", "permission denied"),
        ("writer", "DELETE FROM appointments WHERE false", "permission denied"),
        ("writer", "SELECT id FROM turns LIMIT 1", "permission denied"),
        ("writer", "CREATE TABLE unexpected (id INT)", "permission denied"),
    ],
)
def test_forbidden_privileges(role, query, error):
    result = sql(role, "BEGIN; " + query + "; ROLLBACK")
    assert result.returncode and error in result.stderr


async def test_postgres_owns_row_visibility_and_transaction_scope(
    api_url, agent_url, headers, user_ids
):
    from datetime import UTC, datetime, timedelta
    from uuid import UUID, uuid4

    import httpx

    alice, sam = (UUID(user_ids[name]) for name in ("Alice", "Sam"))
    now = datetime.now(UTC) + timedelta(days=200, minutes=uuid4().int % 10000)
    operation = uuid4()
    async with httpx.AsyncClient(headers=headers, trust_env=False) as client:
        booking = await client.post(
            api_url + "/appointments",
            json={
                "title": "Row policy test",
                "start_at": now.isoformat(),
                "end_at": (now + timedelta(minutes=30)).isoformat(),
                "timezone": "UTC",
            },
            headers={"Idempotency-Key": str(operation)},
        )
        assert booking.status_code == 201, booking.text
        meeting = UUID(booking.json()["id"])
        created = await client.post(agent_url + "/conversations", json={"timezone": "UTC"})
        assert created.status_code == 201, created.text
        conversation = UUID(created.json()["id"])
        assert (
            await client.post(
                f"{agent_url}/conversations/{conversation}/messages",
                json={"message": "List my appointments."},
                headers={"Idempotency-Key": str(uuid4())},
            )
        ).status_code == 200

        def visible(role, actor, query):
            scoped = sql(
                role,
                f"BEGIN; SET LOCAL domesly.actor_id = '{actor}'; {query}; COMMIT; {query}",
            )
            assert scoped.returncode == 0, scoped.stderr
            return scoped.stdout.splitlines()

        reads = f"""
            SELECT count(*) FROM appointments WHERE id = '{meeting}';
            SELECT count(*) FROM operations WHERE operation_id = '{operation}';
            SELECT count(*) FROM appointment_members WHERE appointment_id = '{meeting}';
            SELECT count(*) FROM audit_events WHERE appointment_id = '{meeting}' AND status = 'committed'
        """
        messages = f"""
            SELECT count(*) FROM conversations WHERE id = '{conversation}';
            SELECT count(*) FROM turns WHERE conversation_id = '{conversation}';
            SELECT (count(*) > 0)::int FROM tool_runs
                WHERE turn_id IN (SELECT id FROM turns WHERE conversation_id = '{conversation}')
        """
        assert visible("reader", alice, reads) == ["1"] * 4 + ["0"] * 4
        assert visible("reader", sam, reads) == ["0"] * 8
        assert visible("agent", alice, messages) == ["1"] * 3 + ["0"] * 3
        assert visible("agent", sam, messages) == ["0"] * 6
        assert (
            visible(
                "writer",
                sam,
                f"UPDATE appointments SET status = 'cancelled' WHERE id = '{meeting}' RETURNING id",
            )
            == []
        )
        assert (
            await client.post(
                f"{api_url}/appointments/{meeting}/cancel",
                headers={"Idempotency-Key": str(uuid4())},
            )
        ).status_code == 200


@pytest.mark.parametrize("role,service", [("agent", "api"), ("writer", "agent"), ("reader", "api")])
def test_quotas_are_isolated_by_database_role(role, service):
    result = sql(
        role,
        f"""
        BEGIN;
        SELECT set_config('domesly.actor_id', '00000000-0000-0000-0000-000000000001', true);
        INSERT INTO request_budgets VALUES (domesly_actor(), '{service}', ARRAY[clock_timestamp()]);
        ROLLBACK
    """,
    )
    assert result.returncode and (
        "row-level security" in result.stderr or "read-only" in result.stderr
    )
