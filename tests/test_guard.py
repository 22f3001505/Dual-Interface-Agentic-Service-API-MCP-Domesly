from types import SimpleNamespace

import pytest
from sqlalchemy import text

from app.query_guard import UnsafeRead, guard_read, validate_read

USERS = "SELECT users.id FROM users"


@pytest.mark.parametrize(
    "query",
    [
        "",
        "not sql",
        USERS,
        USERS + " LIMIT ALL",
        USERS + " LIMIT 2101",
        USERS + " LIMIT $1",
        USERS + " WHERE users.id = %(actor)s::uuid LIMIT $0",
        USERS + " LIMIT 1 FOR UPDATE",
        USERS + " LIMIT 1; DROP TABLE users",
        USERS + " UNION " + USERS + " LIMIT 1",
        "DELETE FROM users",
        "WITH x AS (DELETE FROM users RETURNING id) " + USERS + " LIMIT 1",
        "SELECT * FROM users LIMIT 10",
        "SELECT users.password FROM users LIMIT 1",
        "SELECT users.id FROM public.users LIMIT 1",
        "SELECT users.id FROM pg_catalog.pg_user LIMIT 1",
        "SELECT users.id INTO user_copy FROM users LIMIT 1",
        "SELECT pg_sleep(5) FROM users LIMIT 1",
        "SELECT users.name::regprocedure FROM users LIMIT 1",
        "SELECT users.id FROM users WHERE users.id IN (SELECT users.id FROM users) LIMIT 1",
        "SELECT conversations.id FROM conversations LIMIT 1",
        "SELECT (SELECT pg_sleep(5)) FROM users LIMIT 1",
        "SELECT users.id FROM users ORDER BY random() LIMIT 1",
        "SELECT users.name FROM users WHERE users.name = current_user LIMIT 1",
        USERS + " WHERE (users.id, users.name) > (users.id, users.name) LIMIT 1",
        USERS + " WHERE (appointments.start_at, appointments.id) > (1, 2) LIMIT 1",
    ],
)
def test_reject_unsafe_shapes(query):
    with pytest.raises(UnsafeRead):
        validate_read(query, {})


def test_binds_never_become_syntax_and_limits_checked_on_cache_hit():
    stmt = USERS + " WHERE users.name = %(name)s::VARCHAR LIMIT %(limit)s::INTEGER"
    for term in ["Sam", "'; DELETE FROM users; --"]:
        validate_read(stmt, {"name": term, "limit": 1})
    for limit in (None, True, 0, 2101, "1"):
        with pytest.raises(UnsafeRead):
            validate_read(stmt, {"name": "Sam", "limit": limit})
    validate_read(USERS + " LIMIT 2100", {})


def test_driver_guard_rejects_raw_text_even_for_simple_select():
    for compiled in [None, SimpleNamespace(statement=text(USERS))]:
        with pytest.raises(UnsafeRead):
            guard_read(
                None, None, USERS + " LIMIT 1", {}, SimpleNamespace(compiled=compiled), False
            )
