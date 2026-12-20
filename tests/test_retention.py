"""The operator can remove stale history without releasing a committed replay key."""

import json
import os
import subprocess
from datetime import UTC, datetime, timedelta
from unittest.mock import Mock
from uuid import uuid4

import httpx
import pytest
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client
from sqlalchemy.dialects.postgresql import dialect

from scripts import retention
from scripts.recovery import admin_sql, require_disposable


@pytest.mark.parametrize(
    "argv",
    [
        ["--apply"],
        ["--days", "30"],
        ["--batch-size", "50"],
        ["--days", "0", "--batch-size", "1"],
        ["--days", "36501", "--batch-size", "1"],
        ["--days", "1", "--batch-size", "-1"],
        ["--days", "1", "--batch-size", "10001"],
        ["--days", "1", "--batch-size", "5", "--app"],
    ],
)
def test_retention_requires_explicit_bounded_parameters(argv):
    with pytest.raises(SystemExit) as error:
        retention.parse_args(argv)
    assert error.value.code == 2


@pytest.mark.parametrize("apply", [False, True])
def test_retention_limits_each_statement_and_defaults_to_reads(apply):
    argv = ["--days", "30", "--batch-size", "100"]
    options = retention.parse_args(argv + (["--apply"] if apply else []))
    assert options.apply is apply
    connection = Mock()
    cutoff = datetime.now(UTC) - timedelta(days=options.days)
    retention.batch(connection, cutoff, options.batch_size, apply=options.apply)
    queries = [c.args[0].compile(dialect=dialect()) for c in connection.execute.call_args_list]
    assert len(queries) == 2
    for query in queries:
        assert "LIMIT" in str(query)
        assert set(query.params.values()) == {cutoff, options.batch_size}
        if apply:
            assert "FOR UPDATE SKIP LOCKED" in str(query)
        else:
            assert query.statement.is_select
    if apply:
        assert "DELETE FROM audit_events" in str(queries[0])
        assert "UPDATE operations SET result=NULL" in str(queries[1])


def retention_pass(*flags):
    require_disposable()
    output = subprocess.check_output(
        [
            "docker",
            "compose",
            "run",
            "--rm",
            "-T",
            "--no-deps",
            "migrate",
            "python",
            "-m",
            "scripts.retention",
            "--days",
            "30",
            "--batch-size",
            "1",
            *flags,
        ],
        text=True,
        timeout=45,
    )
    result = json.loads(output)
    assert result["mode"] == ("applied" if flags else "dry-run")
    return result["audit_rows"], result["operation_snapshots"]


@pytest.mark.integration
async def test_retention_preserves_key_and_appointment_across_rest_and_mcp(
    api_url, mcp_url, organizer_headers, other_headers
):
    if not os.getenv("COMPOSE_PROJECT_NAME", "").startswith("domesly-check-"):
        pytest.skip("Run scripts/check.sh for the isolated retention test")
    keys = [uuid4(), uuid4()]
    start = datetime(2450, 1, 1, tzinfo=UTC) + timedelta(days=uuid4().int % 5000)
    body = {
        "title": "Retention test",
        "start_at": start.isoformat(),
        "end_at": (start + timedelta(minutes=30)).isoformat(),
        "timezone": "UTC",
    }
    booking = f"{api_url}/appointments"
    lookup = f"{api_url}/operations/{keys[0]}"
    headers = {"Idempotency-Key": str(keys[0])}
    # Operator jobs may outlast Uvicorn's keep-alive between requests. Each
    # observation is independent and must see the final committed DB state.
    async with httpx.AsyncClient(
        headers=organizer_headers,
        trust_env=False,
        timeout=15,
        limits=httpx.Limits(max_keepalive_connections=0),
    ) as client:
        original = await client.post(booking, json=body, headers=headers)
        assert original.status_code == 201
        appointment = f"{booking}/{original.json()['id']}"
        cancel = {"Idempotency-Key": str(keys[1])}
        assert (await client.post(appointment + "/cancel", headers=cancel)).status_code == 200
        for key, age in zip(keys, [90, 60], strict=True):
            admin_sql(f"""
                UPDATE operations SET created_at=now()-interval '{age} days'
                    WHERE operation_id='{key}';
                UPDATE audit_events SET created_at=now()-interval '{age} days'
                    WHERE operation_id='{key}';
            """)
        assert retention_pass() == (1, 1)
        assert (await client.get(lookup)).json()["result"] == original.json()
        assert len((await client.get(appointment + "/history")).json()["events"]) == 2
        assert retention_pass("--apply") == (1, 1)
        history = (await client.get(appointment + "/history")).json()["events"]
        assert [event["version"] for event in history] == [2]
        assert (await client.get(f"{api_url}/operations/{keys[1]}")).status_code == 200
        assert (await client.get(lookup, headers=other_headers)).status_code == 404
        for response in (
            await client.get(lookup),
            await client.post(booking, json=body, headers=headers),
        ):
            assert response.status_code == 410
            assert response.json()["error"]["code"] == "operation_expired"
            assert body["title"] not in response.text
        changed = await client.post(booking, json={**body, "title": "Different"}, headers=headers)
        assert changed.status_code == 409
        assert changed.json()["error"]["code"] == "idempotency_conflict"
        async with (
            streamable_http_client(mcp_url, http_client=client) as (read, write, _),
            ClientSession(read, write) as session,
        ):
            await session.initialize()
            for name, args in (("get_operation_status", {}), ("book_appointment", body)):
                reply = await session.call_tool(name, {**args, "operation_id": str(keys[0])})
                assert (
                    reply.isError
                    and reply.structuredContent["error"]["code"] == "operation_expired"
                )
        assert retention_pass("--apply") == (1, 1)
        assert retention_pass("--apply") == (0, 0)
        assert (await client.get(appointment)).json()["status"] == "cancelled"
        assert (await client.get(appointment + "/history")).json()["events"] == []
