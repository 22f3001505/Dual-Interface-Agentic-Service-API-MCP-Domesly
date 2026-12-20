"""State-machine interleavings and actual privilege failures on disposable projects only."""

import asyncio
import os
from datetime import datetime, timedelta
from pathlib import Path
from uuid import UUID, uuid4, uuid5

import httpx
import pytest

from scripts.recovery import admin_sql

pytestmark = pytest.mark.integration


@pytest.fixture(autouse=True)
def isolated():
    if not os.getenv("COMPOSE_PROJECT_NAME", "").startswith("domesly-check-"):
        pytest.skip("Use scripts/check.sh for disposable failure tests")


@pytest.fixture
async def client(other_headers, agent_url):
    async with httpx.AsyncClient(
        headers=other_headers, base_url=agent_url, timeout=15, trust_env=False
    ) as client:
        yield client


async def conversation(client):
    response = await client.post("conversations", json={"timezone": "UTC"})
    assert response.status_code == 201
    return response.json()["id"]


def date():
    return str((datetime(2390, 1, 1) + timedelta(days=uuid4().int % 5000)).date())


async def send(client, cid, text, key=None, proposal=None):
    return await client.post(
        f"conversations/{cid}/messages",
        headers={"Idempotency-Key": str(key or uuid4())},
        json={"message": text, "proposal_id": proposal},
    )


async def test_approval_cannot_drift_between_tabs_or_retried_previews(client, api_url):
    cid = await conversation(client)
    day = date()
    pointers = []
    for i, name in enumerate(("Alpha", "Beta")):
        book = f"Book a meeting titled {name} on {day} at {10 + i} AM."
        response = await send(client, cid, book)
        assert response.status_code == 200 and "Meeting booked" in response.json()["reply"]
        operation = uuid5(UUID(response.json()["turn_id"]), "mutation")
        meeting = (await client.get(f"{api_url}/operations/{operation}")).json()["result"]
        key = uuid4()
        proposal = (await send(client, cid, "Cancel it.", key)).json()
        assert (await send(client, cid, "Cancel it.", key)).json() == proposal
        assert meeting["id"] in proposal["reply"] and proposal["proposal_id"]
        pointers.append((key, proposal["proposal_id"], f"{api_url}/appointments/{meeting['id']}"))
    (old_key, old, alpha), (_, current, beta) = pointers
    assert old != current
    for rejected in (
        await send(client, cid, "Cancel it.", old_key),
        await send(client, cid, "yes", proposal=old),
        await send(client, cid, "yes"),
        await send(client, cid, "yes, cancel it"),
        await send(client, cid, "confirm", proposal=str(uuid4())),
    ):
        assert rejected.status_code == 409 and rejected.json()["error"]["code"] == "stale_proposal"
    for url in (alpha, beta):
        assert (await client.get(url)).json()["status"] == "scheduled"

    key = uuid4()
    results = await asyncio.gather(*(send(client, cid, "yes", key, current) for _ in range(2)))
    assert {r.status_code for r in results} <= {200, 409}
    success = next(r.json() for r in results if r.status_code == 200)
    assert "Meeting cancelled" in success["reply"]
    assert (await send(client, cid, "yes", key, current)).json() == success
    assert (await send(client, cid, "yes", key, old)).status_code == 409
    assert (await send(client, cid, "yes", proposal=current)).status_code == 409
    assert (await client.get(alpha)).json()["status"] == "scheduled"
    assert (await client.get(beta)).json()["version"] == 2


@pytest.mark.parametrize("receipt", [True, False])
async def test_terminal_record_and_reply_are_atomic_and_committed_write_is_recovered(
    client, api_url, receipt, organizer_headers
):
    # Keep fault injection and replay traffic separate from the calendar scenarios.
    client.headers.update(organizer_headers)
    cid = UUID(await conversation(client))
    key = uuid4()
    tid = uuid5(cid, str(key))
    operation = uuid5(tid, "mutation")
    text = f"Book a meeting titled Reconcile on {date()} at 4 PM."
    path = f"conversations/{cid}"
    admin_sql("REVOKE UPDATE ON turns FROM agent")
    try:
        assert (
            await client.get(str(client.base_url.copy_with(path="/health/ready")))
        ).status_code == 503
        assert (await send(client, cid, text, key)).status_code == 503
        result = (await client.get(f"{api_url}/operations/{operation}")).json()["result"]
        assert result["title"] == "Reconcile"
        messages = (await client.get(path + "/messages")).json()
        assert len(messages) == 1 and messages[0]["status"] == "running"
        events = (await client.get(path + "/runs")).json()
        assert all(row["event"]["status"] != "completed" for row in events)
    finally:
        admin_sql("GRANT UPDATE ON turns TO agent")

    busy = await send(client, cid, text, key)
    assert busy.status_code == 409 and busy.json()["error"]["code"] == "busy"
    assert busy.headers["Retry-After"] == "5"
    assert admin_sql(
        f"SELECT verified_result->>'operation_id' FROM conversations WHERE id='{cid}'"
    ).strip() == str(operation)
    if not receipt:
        # A crash before the result was recorded still requires an authenticated lookup.
        admin_sql(f"UPDATE conversations SET verified_result=NULL WHERE id='{cid}'")
    admin_sql(f"UPDATE conversations SET lease_until=now()-interval '1 second' WHERE id='{cid}'")
    if receipt:
        # Observe only. The agent must finish without a new message or a bearer token.
        async with asyncio.timeout(12):
            while (
                admin_sql(f"SELECT active_turn IS NULL FROM conversations WHERE id='{cid}'").strip()
                != "t"
            ):
                await asyncio.sleep(0.5)
        messages = (await client.get(path + "/messages")).raise_for_status().json()
        assert messages[-1]["status"] == "completed" and result["id"] in messages[-1]["content"]
    replay = (await send(client, cid, text, key)).json()
    assert replay["status"] == "completed" and result["id"] in replay["reply"]
    assert (await send(client, cid, text, key)).json() == replay
    events = (await client.get(path + "/runs")).json()
    assert events[-1]["event"]["recovered"] is True
    assert events[-1]["event"]["status"] == "completed"
    assert sum(row["event"]["status"] == "completed" for row in events) == 1
    assert "Reconcile" not in str(events)
    assert (
        admin_sql(
            f"SELECT in_flight IS NULL AND verified_result IS NULL FROM conversations WHERE id='{cid}'"
        ).strip()
        == "t"
    )
    assert (
        admin_sql(
            f"SELECT count(*) FROM audit_events WHERE operation_id='{operation}' "
            "AND status IN ('committed','replayed')"
        ).strip()
        == "1"
    )
    assert "Attending" in (await send(client, cid, "Who is attending?")).json()["reply"]


@pytest.mark.parametrize(
    "permission",
    [
        "INSERT ON appointments",
        "UPDATE (role) ON appointment_members",
        "DELETE ON participant_slots",
        "SELECT ON participant_slots",
    ],
)
async def test_grant_drift_changes_readiness_across_stack(
    client, api_url, mcp_url, agent_url, permission
):
    probes = [
        str(httpx.URL(url).copy_with(path="/health/ready")) for url in (api_url, mcp_url, agent_url)
    ]
    admin_sql(f"REVOKE {permission} FROM writer")
    try:
        for url in probes:
            assert (await client.get(url)).status_code == 503
    finally:
        admin_sql(f"GRANT {permission} TO writer")
    for url in probes:
        assert (await client.get(url)).status_code == 200


async def test_decline_must_reference_current_preview_and_clears_it(client, api_url):
    cid = await conversation(client)
    response = await send(client, cid, f"Book a meeting on {date()} at 2 PM.")
    operation = uuid5(UUID(response.json()["turn_id"]), "mutation")
    snapshot = (await client.get(f"{api_url}/operations/{operation}")).json()["result"]
    key = uuid4()
    preview = (await send(client, cid, "Cancel it.", key)).json()["proposal_id"]
    assert (await send(client, cid, "no", proposal=str(uuid4()))).status_code == 409
    assert (await send(client, cid, "no")).status_code == 409
    decline = await send(client, cid, "no", proposal=preview)
    assert decline.status_code == 200 and "won't" in decline.json()["reply"]
    assert (await send(client, cid, "Cancel it.", key)).status_code == 409
    assert (await send(client, cid, "yes", proposal=preview)).status_code == 409
    assert (await client.get(f"{api_url}/appointments/{snapshot['id']}")).json() == snapshot


async def test_expired_lease_cannot_write_after_recovery_and_idle_users_are_swept(client):
    import subprocess

    cid = UUID(await conversation(client))
    keep = UUID(await conversation(client))
    # Exercise an old in-memory worker against the same real database as the agent.
    script = Path(__file__).with_name("lease_scenario.py")
    subprocess.run(
        ["docker", "compose", "exec", "-T", "agent", "python", "-", str(cid)],
        input=script.read_text(),
        text=True,
        check=True,
        timeout=25,
    )
    assert admin_sql(f"SELECT count(*) FROM conversations WHERE id='{cid}'").strip() == "0"
    assert (await client.get(f"conversations/{keep}/messages")).status_code == 200


async def test_directory_substrings_never_invite_or_remove_the_wrong_guest(client, api_url):
    cid = await conversation(client)
    day = date()
    request = f"Book a meeting titled Budget with Ali on {day} at 10 AM."
    first = (await send(client, cid, request)).json()
    assert "participant name" in first["reply"]
    assert (
        await client.get(f"{api_url}/operations/{uuid5(UUID(first['turn_id']), 'mutation')}")
    ).status_code == 404
    corrected = (await send(client, cid, "Alice")).json()
    assert "Meeting booked" in corrected["reply"]
    key = uuid5(UUID(corrected["turn_id"]), "mutation")
    meeting = (await client.get(f"{api_url}/operations/{key}")).json()["result"]
    assert meeting["title"] == "Budget" and {m["name"] for m in meeting["members"]} == {
        "Alice",
        "Sam",
    }
    assert "participant name" in (await send(client, cid, "Remove Ali.")).json()["reply"]
    assert (await client.get(f"{api_url}/appointments/{meeting['id']}")).json() == meeting
    preview = (await send(client, cid, "Alice")).json()
    assert "Remove Alice" in preview["reply"] and meeting["id"] in preview["reply"]
    assert (await client.get(f"{api_url}/appointments/{meeting['id']}")).json() == meeting
    confirmed = await send(client, cid, "Yes", proposal=preview["proposal_id"])
    assert confirmed.json()["reply"].startswith("Member removed")
    after = (await client.get(f"{api_url}/appointments/{meeting['id']}")).json()
    assert [m["name"] for m in after["members"]] == ["Sam"]
    assert after["version"] == meeting["version"] + 1


async def test_agent_calendar_cursor_reaches_eleventh_meeting_without_retargeting(client, api_url):
    from datetime import UTC
    from zoneinfo import ZoneInfo

    zone = ZoneInfo("UTC" if datetime.now(UTC).hour < 22 else "Asia/Kolkata")
    created = await client.post("conversations", json={"timezone": zone.key})
    cid = created.json()["id"]
    start = datetime.now(zone).replace(hour=15, minute=0, second=0, microsecond=0) + timedelta(
        days=1
    )
    booked = []
    for i in range(11):
        slot = start + timedelta(minutes=10 * i)
        response = await client.post(
            f"{api_url}/appointments",
            headers={"Idempotency-Key": str(uuid4())},
            json={
                "title": f"Page test {i}",
                "timezone": zone.key,
                "start_at": slot.isoformat(),
                "end_at": (slot + timedelta(minutes=10)).isoformat(),
            },
        )
        assert response.status_code == 201, response.text
        booked.append(response.json()["id"])
    first = (await send(client, cid, "List my meetings tomorrow.")).json()["reply"]
    assert "Next page" in first and all(key in first for key in booked[:10])
    assert booked[-1] not in first
    second = (await send(client, cid, "Next page.")).json()["reply"]
    assert booked[-1] in second and "Next page" not in second
    assert all(key not in second for key in booked[:10])
    attempt = (await send(client, cid, "Cancel it.")).json()
    assert "Which meeting" in attempt["reply"] and attempt["proposal_id"] is None
    for key in booked:
        response = await client.post(
            f"{api_url}/appointments/{key}/cancel", headers={"Idempotency-Key": str(uuid4())}
        )
        assert response.status_code == 200
