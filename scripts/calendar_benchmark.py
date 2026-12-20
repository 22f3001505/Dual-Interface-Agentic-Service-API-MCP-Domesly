"""Compare populated calendar pages on one isolated stack through the public API."""

import json
from datetime import UTC, datetime, timedelta
from time import monotonic
from typing import Any

import httpx
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client

from scripts.recovery import admin_sql

# This fixed dataset represents history imported without web traffic. Membership,
# ownership and slot constraints are the same as for ordinary appointments.
HISTORY = """
    CREATE TEMP TABLE fixture ON COMMIT DROP AS
        SELECT gen_random_uuid() AS id, n,
               timestamptz '1997-01-01 09:00:00+00' + n * interval '24 hours' AS begins
        FROM generate_series(1,10000) AS n;
    INSERT INTO appointments (id, organizer_id, title, start_at, end_at, timezone)
        SELECT f.id, u.id, 'History ' || f.n, f.begins, f.begins + interval '30 minutes', 'UTC'
        FROM fixture f CROSS JOIN users u WHERE u.name = 'Sam';
    INSERT INTO appointment_members (appointment_id, user_id, role)
        SELECT f.id, u.id, CASE WHEN u.name = 'Sam' THEN 'organizer' ELSE 'required' END
        FROM fixture f CROSS JOIN users u;
    INSERT INTO participant_slots (appointment_id, user_id, start_at, end_at)
        SELECT f.id, u.id, f.begins, f.begins + interval '30 minutes'
        FROM fixture f CROSS JOIN users u;
    ANALYZE appointments;
    ANALYZE appointment_members;
    ANALYZE participant_slots;
"""


async def page_timings(
    client: httpx.AsyncClient, api: str, headers: dict[str, str], samples: int = 12
) -> dict[str, list[float]]:
    """Compare the same 100-row page with and without skipping 9,700 older rows."""

    async def page(**params: str | int) -> tuple[dict[str, Any], float]:
        start = monotonic()
        response = await client.get(
            api + "/appointments", params={"limit": 100, **params}, headers=headers
        )
        elapsed = 1000 * (monotonic() - start)
        assert response.status_code == 200, response.text
        return response.json(), elapsed

    previous, _ = await page(offset=9600)
    cursor = previous["next_cursor"]
    assert cursor
    cutoff = datetime(1997, 1, 1, 9, 15, tzinfo=UTC) + timedelta(days=9701)
    paths = {
        "first": {},
        "offset": {"offset": 9700},
        "cursor": {"cursor": cursor},
        "overlap": {"start_at": cutoff.isoformat()},
    }
    timings: dict[str, list[float]] = {path: [] for path in paths}
    for i in range(samples + 1):
        deep: list[list[dict[str, Any]]] = []
        # Discard the cold run, then rotate query order to distribute cache effects.
        order = list(paths)
        shift = i % len(order)
        for name in order[shift:] + order[:shift]:
            data, elapsed = await page(**paths[name])
            meetings = data["appointments"]
            begin = 1 if name == "first" else 9701
            assert [m["title"] for m in meetings] == [
                f"History {n}" for n in range(begin, begin + 100)
            ]
            assert all(len(m["members"]) == 4 for m in meetings)
            if name != "first":
                deep.append(meetings)
            if i:
                timings[name].append(elapsed)
        assert deep[0] == deep[1] == deep[2], "Offset, cursor and overlap pages differ"
    return timings


async def mcp_page_timings(url: str, headers: dict[str, str], samples: int = 12) -> list[float]:
    """Measure full protocol validation and decoding over one initialized session."""
    timings = []
    async with (
        httpx.AsyncClient(headers=headers, timeout=12, trust_env=False) as http,
        streamable_http_client(url, http_client=http) as (read, write, _),
        ClientSession(read, write) as session,
    ):
        await session.initialize()
        previous = await session.call_tool("list_appointments", {"offset": 9600, "limit": 100})
        assert previous.structuredContent and previous.structuredContent["ok"]
        args = {"cursor": previous.structuredContent["data"]["next_cursor"], "limit": 100}
        for i in range(samples + 1):
            start = monotonic()
            response = await session.call_tool("list_appointments", args)
            elapsed = (monotonic() - start) * 1000
            assert not response.isError and response.structuredContent
            meetings = response.structuredContent["data"]["appointments"]
            assert [m["title"] for m in meetings] == [f"History {n}" for n in range(9701, 9801)]
            assert all(len(m["members"]) == 4 for m in meetings)
            if i:
                timings.append(elapsed)
    return timings


def database_metrics() -> dict[str, int]:
    """Collect aggregate counts only, without retrieving individual user records."""
    raw = admin_sql("""
        SELECT json_build_object(
            'committed', count(*) FILTER (WHERE status = 'committed'),
            'replayed', count(*) FILTER (WHERE status = 'replayed'),
            'conflicts', count(*) FILTER (WHERE error_code = 'conflict'),
            'reads', count(*) FILTER (WHERE status = 'read'),
            'completed', (SELECT count(*) FROM turns WHERE status = 'completed'),
            'unfinished', (SELECT count(*) FROM turns WHERE status <> 'completed'),
            'retries', (SELECT count(*) FROM tool_runs WHERE event->>'status' = 'retry'),
            'deadlocks', (SELECT deadlocks FROM pg_stat_database WHERE datname = current_database()),
            'temp_bytes', (SELECT temp_bytes FROM pg_stat_database WHERE datname = current_database()),
            'idle_transactions', (SELECT count(*) FROM pg_stat_activity
                WHERE datname = current_database() AND state LIKE 'idle in transaction%')
        ) FROM audit_events;
    """)
    return {k: int(v) for k, v in json.loads(raw).items()}


def verify_metrics(
    before: dict[str, int], after: dict[str, int], races: int, chats: int
) -> dict[str, int]:
    """Match independent database evidence to the observed HTTP outcomes."""
    counts = {key: value - before[key] for key, value in after.items()}
    # A gauge, unlike all the other counters above.
    counts["idle_transactions"] = after["idle_transactions"]
    expected = {
        "committed": 2 * races,
        "replayed": races,
        "conflicts": races,
        "completed": 2 * chats,
        "unfinished": 0,
        "deadlocks": 0,
        "idle_transactions": 0,
    }
    assert expected.items() <= counts.items(), counts
    # A live planner can issue extra reads but each turn must have verified data.
    assert counts["reads"] >= races + 2 * chats, counts
    return counts
