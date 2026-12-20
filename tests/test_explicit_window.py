"""A model should not need to regenerate a fully specified interval."""

import json
from datetime import UTC, datetime
from uuid import uuid4

import httpx
import pytest
from mcp.types import Tool

from app.agent.providers import LiveProvider, Turn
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

    turn = Turn(f"Book from {START} to {END} with Sam", [], {}, NOW, uuid4(), uuid4())
    tools = {
        name: Tool(name=name, inputSchema=INPUTS[name].model_json_schema())
        for name in ("find_users", "book_appointment")
    }
    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as http:
        action = await LiveProvider(http).choose(turn, tools)
    assert action.arguments == {
        "title": "Call",
        "guest_names": ["Sam"],
        "start_at": START,
        "end_at": END,
        "timezone": "UTC",
    }


def test_bound_window_instructions_count_toward_context_limit():
    from app.agent.providers import MAX_CONTEXT_CHARS, _messages

    turn = Turn(f"Book from {START} to {END} with Sam", [], {}, NOW, uuid4(), uuid4())
    size = len(json.dumps(_messages(turn), ensure_ascii=False))
    empty = {"role": "user", "content": ""}
    remaining = MAX_CONTEXT_CHARS - size - len(json.dumps(empty)) - 2
    turn.history = [{**empty, "content": "x" * remaining}]
    assert len(json.dumps(_messages(turn), ensure_ascii=False)) == MAX_CONTEXT_CHARS
    messages = _messages(turn, fixed_window=True)
    assert "exact start" in messages[0]["content"]
    assert len(json.dumps(messages, ensure_ascii=False)) <= MAX_CONTEXT_CHARS
