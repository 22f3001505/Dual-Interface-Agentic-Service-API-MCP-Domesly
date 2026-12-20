"""Exercise the live adapter with only the external model endpoint substituted."""

import json
from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

import httpx
import pytest
from mcp import ClientSession

from app.agent import runtime


@pytest.mark.integration
@pytest.mark.parametrize("lose_commit_response", [False, True])
async def test_model_tool_calls_reach_real_mcp_and_require_confirmation(
    monkeypatch, mcp_url, api_url, headers, user_ids, lose_commit_response
):
    monkeypatch.setenv("LLM_PROVIDER", "live")
    monkeypatch.setenv("LLM_BASE_URL", "https://model.invalid/v1")
    monkeypatch.setenv("LLM_MODEL", "test")
    monkeypatch.setenv("LLM_API_KEY", "fake-model-token")
    monkeypatch.setenv("MCP_URL", mcp_url)
    start = datetime(2201, 1, 1, tzinfo=UTC) + timedelta(days=uuid4().int % 5000)
    window = dict(
        start_at=start.isoformat(),
        end_at=(start + timedelta(minutes=30)).isoformat(),
        timezone="UTC",
    )
    calls = []
    model_clients = []
    mcp_requests = []
    send = httpx.AsyncClient.send

    async def model_or_network(self, request, **kwargs):
        if request.url.host != "model.invalid":
            if str(request.url) == mcp_url and request.method == "POST":
                mcp_requests.append(json.loads(request.content)["method"])
            return await send(self, request, **kwargs)
        assert request.url.path == "/v1/chat/completions"
        model_clients.append(self)
        assert request.headers["authorization"] == "Bearer fake-model-token"
        assert headers["Authorization"].split()[1] not in request.content.decode()
        body = json.loads(request.content)
        functions = {item["function"]["name"] for item in body["tools"]}
        if len(calls) < 2:
            assert {"find_users", "check_availability", "book_appointment"} <= functions
        else:
            # A positive roster check binds the exact guest IDs and time on the server.
            assert functions == {"book_appointment", "clarify", "answer"}
            proposal = next(
                item["function"]
                for item in body["tools"]
                if item["function"]["name"] == "book_appointment"
            )
            assert proposal["parameters"]["required"] == ["title"]
            assert set(proposal["parameters"]["properties"]) == {"title"}
        assert "get_operation_status" not in functions
        last = body["messages"][-1]
        if not calls:
            name, args = "find_users", {"query": "Rahul"}
        else:
            observation = json.loads(last["content"])
            assert last["role"] == "tool"
            if len(calls) == 1:
                window["member_ids"] = [observation["users"][0]["id"]]
                name, args = "check_availability", window
            else:
                assert observation == {"available": True}
                name, args = "book_appointment", {"title": "Contract test"}
        calls.append(name)
        tool_call = {"type": "function", "function": {"name": name, "arguments": json.dumps(args)}}
        choice = {"finish_reason": "tool_calls", "message": {"tool_calls": [tool_call]}}
        return httpx.Response(200, request=request, json={"choices": [choice]})

    monkeypatch.setattr(httpx.AsyncClient, "send", model_or_network)
    call_tool = ClientSession.call_tool
    mutations = 0

    async def call_with_fault(self, name, *args, **kwargs):
        nonlocal mutations
        result = await call_tool(self, name, *args, **kwargs)
        if name == "book_appointment":
            mutations += 1
            if lose_commit_response:
                raise httpx.ReadError("Simulated loss of a committed response")
        return result

    monkeypatch.setattr(ClientSession, "call_tool", call_with_fault)
    steps = []

    async def record(event):
        steps.append(event)

    async def ask(prompt, state):
        return await runtime.run(
            message=prompt,
            state=state,
            history=[],
            timezone="UTC",
            actor_id=UUID(user_ids["Alice"]),
            token=headers["Authorization"].split()[1],
            conversation_id=cid,
            request_id=uuid4(),
            correlation_id=uuid4(),
            turn_id=uuid4(),
            record=record,
        )

    cid = uuid4()
    preview, state = await ask(f"Set aside half an hour with Rahul at {start.isoformat()}", {})
    assert "yes or no" in preview and "Rahul" in preview
    assert calls == ["find_users", "check_availability", "book_appointment"]
    assert len(set(model_clients)) == 1 and model_clients[0].is_closed
    assert not any(s["status"] == "committed" for s in steps)
    assert mcp_requests.count("initialize") == 1
    assert mcp_requests.count("tools/call") == 2
    reply, state = await ask("Yes", state)
    assert "Meeting booked" in reply and len(calls) == 3
    assert mutations == 1
    assert mcp_requests.count("initialize") == (3 if lose_commit_response else 2)
    assert (
        any(s["status"] == "committed" and "after retryable failure" in s["summary"] for s in steps)
        is lose_commit_response
    )
    async with httpx.AsyncClient(base_url=api_url, headers=headers, trust_env=False) as api:
        path = "appointments/" + state["last_appointment_id"]
        snapshot = (await api.get(path)).json()
        assert {m["name"] for m in snapshot["members"]} == {"Alice", "Rahul"}
        assert snapshot["title"] == "Contract test"
        assert datetime.fromisoformat(snapshot["start_at"]) == start
        assert datetime.fromisoformat(snapshot["end_at"]) == start + timedelta(minutes=30)
        assert (
            await api.post(path + "/cancel", headers={"Idempotency-Key": str(uuid4())})
        ).status_code == 200


@pytest.mark.integration
async def test_partial_model_availability_query_checks_actual_busy_guest(
    api_url, mcp_url, headers, other_headers, monkeypatch
):
    from unittest.mock import AsyncMock

    from app.agent.client import RemoteTools
    from app.agent.providers import Action, Turn

    # Sam is busy. The model resolves Sam, then accidentally asks for Alice alone.
    day = datetime(2281, 1, 1, 11, tzinfo=UTC) + timedelta(days=uuid4().int % 1800)
    window = {
        "start_at": day.isoformat(),
        "end_at": (day + timedelta(minutes=30)).isoformat(),
        "timezone": "UTC",
    }
    monkeypatch.setenv("MCP_URL", mcp_url)
    from app.identity import USERS

    async with httpx.AsyncClient(headers=other_headers, trust_env=False) as client:
        booking = await client.post(
            api_url + "/appointments",
            headers={"Idempotency-Key": str(uuid4())},
            json={"title": "Private", **window},
        )
        assert booking.status_code == 201
        try:
            solo = await client.post(api_url + "/availability/check", headers=headers, json=window)
            assert solo.json() == {"available": True}
            planner = AsyncMock()
            planner.confirm_writes = True
            planner.choose.side_effect = [
                Action("find_users", {"query": "Sam"}),
                Action("check_availability", {**window, "member_ids": []}),
                Action("answer"),
            ]
            request = Turn(
                f"Is Sam free on {day.date()} at 11 AM?",
                [],
                {},
                datetime.now(UTC),
                USERS["Alice"],
                uuid4(),
            )
            async with RemoteTools(headers["Authorization"].split()[1], uuid4(), uuid4()) as tools:
                reply = await runtime.Agent(planner, tools, AsyncMock()).execute(request)
            assert "unavailable for you and Sam" in reply
            assert "Private" not in reply and "pending_action" not in request.state
        finally:
            response = await client.post(
                api_url + "/appointments/" + booking.json()["id"] + "/cancel",
                headers={"Idempotency-Key": str(uuid4())},
            )
            assert response.status_code == 200
