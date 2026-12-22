"""Exercise the streaming response boundary without using provider credentials."""

import httpx
import pytest
from runtime_support import CATALOG, turn

from app.agent.providers import MAX_PROVIDER_BYTES, LiveProvider, _provider_json
from app.agent.turn import Action, InvalidDecision


@pytest.mark.parametrize("compressed", [False, True])
async def test_provider_read_is_bounded_and_closes_stream_on_error(compressed):
    consumed = 0

    async def body():
        nonlocal consumed
        for _ in range(100):
            consumed += 1
            yield b"x" * 65_536

    def reply(request):
        assert request.headers["Accept-Encoding"] == "identity"
        assert request.headers["Authorization"] == "Bearer fixture"
        nonlocal response
        headers = {"Content-Encoding": "gzip"} if compressed else {}
        response = httpx.Response(200, content=body(), headers=headers)
        return response

    response = None
    async with httpx.AsyncClient(transport=httpx.MockTransport(reply)) as client:
        with pytest.raises(InvalidDecision):
            await _provider_json(client, "https://model.invalid/v1/models", "fixture")
        assert response.is_closed
        assert consumed == (0 if compressed else MAX_PROVIDER_BYTES // 65_536 + 1)


@pytest.mark.parametrize(
    "content",
    [b"not JSON", b"[]", b"[" * 3000 + b"]" * 3000, b'{"data":[],"data":[]}', b'{"usage":NaN}'],
)
async def test_provider_response_must_be_a_decodable_json_object(content):
    async with httpx.AsyncClient(
        transport=httpx.MockTransport(lambda request: httpx.Response(200, content=content))
    ) as client:
        with pytest.raises(InvalidDecision):
            await _provider_json(client, "https://model.invalid/v1/models", "fixture")


@pytest.mark.parametrize(
    "fault",
    [
        "multiple choices",
        "multiple calls",
        "ambiguous stop",
        "truncated",
        "duplicate arguments",
        "nonfinite",
        "unknown call",
        "legacy call",
        "malformed message",
    ],
)
async def test_provider_rejects_ambiguous_actions_even_after_a_verified_observation(
    monkeypatch, fault
):
    monkeypatch.setenv("LLM_API_KEY", "unit")
    monkeypatch.setenv("LLM_MODEL", "unit")
    args = {
        "duplicate arguments": '{"query":"Sam","query":"Rahul"}',
        "nonfinite": '{"query":Infinity}',
    }.get(fault, '{"query":"Sam"}')
    call = {"type": "function", "function": {"name": "find_users", "arguments": args}}
    message = {"tool_calls": [call]}
    choice = {"finish_reason": "tool_calls", "message": message}
    choices = [choice]
    if fault == "multiple choices":
        choices.append(choice)
    elif fault == "multiple calls":
        message["tool_calls"].append(call)
    elif fault == "ambiguous stop":
        choice["finish_reason"] = "stop"
    elif fault == "truncated":
        choice["finish_reason"] = "length"
    elif fault == "unknown call":
        call["type"] = "custom"
    elif fault == "legacy call":
        message["function_call"] = call["function"]
    elif fault == "malformed message":
        choice["message"] = None
    transport = httpx.MockTransport(lambda _: httpx.Response(200, json={"choices": choices}))
    async with httpx.AsyncClient(transport=transport) as client:
        request = turn("Find my team")
        request.observations.append((Action("list_appointments"), {"appointments": []}))
        with pytest.raises(InvalidDecision):
            await LiveProvider(client).choose(request, CATALOG)
