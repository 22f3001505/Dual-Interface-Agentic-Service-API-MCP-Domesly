"""A model should not need to regenerate a fully specified interval."""

import json
from datetime import UTC, datetime
from uuid import uuid4

import httpx
import pytest
from mcp.types import Tool
from runtime_support import CATALOG, MEETING, RAHUL, REFERENCE, Stub, ok, turn

from app.agent.providers import LiveProvider
from app.agent.turn import QUESTIONS, InvalidDecision, Turn
from app.agent.windows import explicit_window
from app.schemas import INPUTS

START = "2031-06-30T23:50:00Z"
END = "2031-07-01T00:20:00Z"
NOW = datetime(2030, 6, 1, tzinfo=UTC)


@pytest.mark.parametrize(
    "text",
    [
        f"From {START} until {END}.",
        f"Start at {START} and end at {END}.",
        f"Set aside {START} to {END} in UTC.",
    ],
)
def test_cross_midnight(text):
    assert explicit_window(text, NOW) == {"start_at": START, "end_at": END, "timezone": "UTC"}


@pytest.mark.parametrize(
    "text",
    [
        f'Call it "From {START} to {END}".',
        f"{START} to {END} or {START} to {END}",
        f"{END} to {START}",
        f"From {START} to {END} in UTC or Asia/Kolkata",
        f"From {START} to {END} in Mars/Base",
        "2029-05-06T12:00 to 2029-05-06T13:00",
    ],
)
def test_ambiguous_or_invalid_range_is_not_bound(text):
    assert explicit_window(text, NOW) is None


async def test_model_only_supplies_names_and_title_for_a_bound_window(monkeypatch):
    monkeypatch.setenv("LLM_MODEL", "fixture")
    monkeypatch.setenv("LLM_API_KEY", "fixture")

    async def respond(request):
        payload = json.loads(request.content)
        first = next(
            row["function"]
            for row in payload["tools"]
            if row["function"]["name"] == "book_appointment"
        )
        assert set(first["parameters"]["properties"]) == {"guest_names", "title"}
        args = {"title": "Call", "guest_names": ["Sam"], "start_at": "invented"}
        fn = {"name": "book_appointment", "arguments": json.dumps(args)}
        message = {"tool_calls": [{"type": "function", "function": fn}]}
        return httpx.Response(
            200, json={"choices": [{"finish_reason": "tool_calls", "message": message}]}
        )

    request = Turn(f"Book from {START} to {END} with Sam", [], {}, NOW, uuid4(), uuid4())
    tools = {
        name: Tool(name=name, inputSchema=INPUTS[name].model_json_schema())
        for name in ("find_users", "book_appointment")
    }
    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as http:
        action = await LiveProvider(http).choose(request, tools)
    assert action.arguments == {
        "title": "Call",
        "guest_names": ["Sam"],
        "start_at": START,
        "end_at": END,
        "timezone": "UTC",
    }


def test_bound_window_instructions_count_toward_context_limit():
    from app.agent.prompts import MAX_CONTEXT_CHARS, _messages

    request = Turn(f"Book from {START} to {END} with Sam", [], {}, NOW, uuid4(), uuid4())
    size = len(json.dumps(_messages(request), ensure_ascii=False))
    empty = {"role": "user", "content": ""}
    remaining = MAX_CONTEXT_CHARS - size - len(json.dumps(empty)) - 2
    request.history = [{**empty, "content": "x" * remaining}]
    assert len(json.dumps(_messages(request), ensure_ascii=False)) == MAX_CONTEXT_CHARS
    messages = _messages(request, fixed_window=True)
    assert "exact start" in messages[0]["content"]
    assert len(json.dumps(messages, ensure_ascii=False)) <= MAX_CONTEXT_CHARS


def planner_response(name, args):
    fn = {"name": name, "arguments": json.dumps(args)}
    message = {"tool_calls": [{"type": "function", "function": fn}]}
    return httpx.Response(
        200, json={"choices": [{"finish_reason": "tool_calls", "message": message}]}
    )


@pytest.mark.parametrize(
    "guest",
    [
        "Rahul",
        "Rahul and Bob",
        "Rahul & Bob",
        "Rahul, Bob, and Sam",
        "Rahul and Bob, from",
        'Rahul and Bob called "Review" from',
    ],
)
async def test_direct_booking_binds_title_and_checks_every_guest(monkeypatch, guest):
    monkeypatch.setenv("LLM_MODEL", "fixture")
    monkeypatch.setenv("LLM_API_KEY", "fixture")
    if guest.endswith("from"):
        request = turn(f"Book a meeting with {guest} {START} to {END} in UTC.")
    else:
        request = turn(
            f'Please pencil in a call called "Code or cancel" with {guest}. Start at {START} and end at {END} in UTC.'
        )
    calls = []

    async def respond(req):
        tools = [t["function"] for t in json.loads(req.content)["tools"]]
        calls.append({t["name"] for t in tools})
        return planner_response("book_appointment", {"title": "Invented", "guest_names": ["Rahul"]})

    client = Stub(ok({"users": [RAHUL]}), ok({"available": True}))
    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as http:
        reply = await client.agent(LiveProvider(http)).execute(request)
    assert calls == [{"book_appointment", "clarify"}]
    if guest == "Rahul":
        assert "Reply yes or no" in reply
        assert [c.name for c in client.calls] == ["find_users", "check_availability"]
        args = request.state["pending_action"]["arguments"]
        assert args["title"] == "Code or cancel"
        assert args["member_ids"] == [RAHUL["id"]]
        assert args["start_at"] == START and args["end_at"] == END
    else:
        assert reply == QUESTIONS["member"]
        assert [c.name for c in client.calls] == ["find_users"]
        assert "pending_action" not in request.state


@pytest.mark.parametrize(
    ("name", "args"),
    [
        ("find_users", {"query": "Sam"}),
        ("book_appointment", {"title": "Meeting"}),
        ("book_appointment", {"title": "Meeting", "guest_names": [], "member_ids": []}),
    ],
)
async def test_direct_planner_accepts_only_offered_shape(monkeypatch, name, args):
    monkeypatch.setenv("LLM_MODEL", "fixture")
    monkeypatch.setenv("LLM_API_KEY", "fixture")
    request = turn(f"Book a meeting from {START} to {END} with Sam.")
    transport = httpx.MockTransport(lambda req: planner_response(name, args))
    async with httpx.AsyncClient(transport=transport) as http:
        with pytest.raises(InvalidDecision):
            await LiveProvider(http).choose(request, CATALOG)


async def test_conditional_request_preserves_planning_options(monkeypatch):
    monkeypatch.setenv("LLM_MODEL", "fixture")
    monkeypatch.setenv("LLM_API_KEY", "fixture")
    request = turn(f"Book from {START} to {END} only if Sam is free.")

    async def respond(req):
        names = {t["function"]["name"] for t in json.loads(req.content)["tools"]}
        assert {"book_appointment", "clarify", "check_availability", "find_users"} <= names
        return planner_response("clarify", {"topic": "intent"})

    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as http:
        assert (await LiveProvider(http).choose(request, CATALOG)).name == "clarify"


async def test_live_direct_cancel_still_reads_current_version_before_preview():
    request = turn("Cancel that meeting.", REFERENCE)
    client = Stub(ok(MEETING))
    reply = await client.agent(LiveProvider()).execute(request)
    assert "Reply yes or no" in reply
    assert [a.name for a in client.calls] == ["get_appointment"]
    assert request.state["pending_action"]["arguments"]["expected_version"] == MEETING["version"]


@pytest.mark.parametrize("check_first", [False, True])
async def test_quote_survives_clarification_and_directory_lookup(monkeypatch, check_first):
    monkeypatch.setenv("LLM_MODEL", "fixture")
    monkeypatch.setenv("LLM_API_KEY", "fixture")
    request = turn(
        f'Please pencil in a call called "Review" with Rahul. Start at {START} and end at {END} in UTC.'
    )
    roster = {"member_ids": [RAHUL["id"]]}
    steps = [("clarify", {"topic": "member"})]
    if check_first:
        steps.append(("check_availability", roster))
    steps.append(("book_appointment", {"title": "Invented", **({} if check_first else roster)}))

    async def respond(req):
        return planner_response(*steps.pop(0))

    client = Stub(ok({"users": [RAHUL]}), ok({"available": True}))
    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as http:
        reply = await client.agent(LiveProvider(http)).execute(request)
    assert not steps
    assert "Review" in reply and "Invented" not in reply
    assert request.state["pending_action"]["arguments"]["title"] == "Review"
    assert [c.name for c in client.calls] == ["find_users", "check_availability"]
