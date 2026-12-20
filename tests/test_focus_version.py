"""A follow-up edit must respect the meeting version the user saw."""

from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock
from uuid import uuid4

import httpx
import pytest
from mcp.types import Tool

from app.agent.demo import DemoProvider
from app.agent.providers import Turn
from app.agent.runtime import Agent
from app.agent.state import ConversationState
from app.schemas import INPUTS, MUTATIONS


@pytest.mark.parametrize("edit", ["Move it to 11 AM", "Add Priya"])
async def test_automatic_edit_cannot_follow_a_concurrent_date_change(edit):
    now = datetime(2030, 5, 6, 9, tzinfo=UTC)
    actor = uuid4()
    meeting = {
        "id": str(uuid4()),
        "organizer_id": str(actor),
        "title": "Review",
        "status": "scheduled",
        "version": 4,
        "timezone": "UTC",
        "start_at": "2030-05-07T10:00:00Z",
        "end_at": "2030-05-07T10:30:00Z",
        "members": [{"id": str(actor), "name": "Alice", "role": "organizer"}],
    }
    changed = {
        **meeting,
        "version": 5,
        "start_at": "2030-05-15T15:00:00Z",
        "end_at": "2030-05-15T15:30:00Z",
    }
    client = AsyncMock()
    client.discover.return_value = {
        name: Tool(name=name, inputSchema=schema.model_json_schema())
        for name, schema in INPUTS.items()
    }
    results = [{"appointments": [meeting]}]
    unexpected_write = {**changed, "version": 6}
    if edit == "Add Priya":
        guest = {"id": str(uuid4()), "name": "Priya"}
        results.append({"users": [{**guest, "timezone": "UTC"}]})
        unexpected_write["members"] = [*changed["members"], {**guest, "role": "required"}]
    else:
        unexpected_write.update(start_at="2030-05-15T11:00:00Z", end_at="2030-05-15T11:30:00Z")
    client.call.side_effect = [
        {"ok": True, "data": r} for r in [*results, changed, unexpected_write]
    ]
    first = Turn("List my meetings tomorrow", [], {}, now, actor, uuid4())
    assert "2030-05-07" in await Agent(DemoProvider(), client, AsyncMock()).execute(first)
    saved = ConversationState.model_validate(first.state).as_data()
    followup = Turn(edit, [], saved.copy(), now, actor, uuid4())
    stage = AsyncMock()
    reply = await Agent(DemoProvider(), client, AsyncMock(), stage=stage).execute(followup)
    assert "The meeting has changed" in reply
    assert saved["last_appointment_version"] == meeting["version"]
    stage.assert_not_awaited()
    assert all(call.args[0].name not in MUTATIONS for call in client.call.await_args_list)
    assert "last_appointment_id" not in followup.state
    assert "last_appointment_version" not in followup.state


@pytest.mark.integration
async def test_rest_reschedule_invalidates_a_focused_member_edit(
    agent_url, api_url, organizer_headers
):
    start = datetime(2300, 1, 1, 10, tzinfo=UTC) + timedelta(days=uuid4().int % 10000)

    def window(at):
        return {
            "timezone": "UTC",
            "start_at": at.isoformat(),
            "end_at": (at + timedelta(minutes=30)).isoformat(),
        }

    def key():
        return {"Idempotency-Key": str(uuid4())}

    async with httpx.AsyncClient(headers=organizer_headers, timeout=20, trust_env=False) as client:
        conversation = await client.post(f"{agent_url}/conversations", json={"timezone": "UTC"})
        assert conversation.status_code == 201, conversation.text
        messages = f"{agent_url}/conversations/{conversation.json()['id']}/messages"

        async def ask(message):
            response = await client.post(messages, headers=key(), json={"message": message})
            assert response.status_code == 200, response.text
            assert response.json()["status"] == "completed"
            return response.json()["reply"]

        booking = await client.post(
            f"{api_url}/appointments", headers=key(), json={"title": "Review", **window(start)}
        )
        assert booking.status_code == 201, booking.text
        meeting_id = booking.json()["id"]
        url = f"{api_url}/appointments/{meeting_id}"
        try:
            assert meeting_id in await ask(f"Show {meeting_id}")
            moved = await client.patch(
                f"{url}/reschedule", headers=key(), json=window(start + timedelta(days=1))
            )
            assert moved.status_code == 200, moved.text
            assert "The meeting has changed" in await ask("Add Priya.")
            assert "Which meeting" in await ask("Add Priya.")
            assert (await client.get(url)).json() == moved.json()
        finally:
            assert (await client.post(f"{url}/cancel", headers=key())).status_code == 200
