"""Exercise the streaming response boundary without using provider credentials."""

import httpx
import pytest

from app.agent.providers import MAX_PROVIDER_BYTES, _provider_json
from app.agent.turn import InvalidDecision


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


@pytest.mark.parametrize("content", [b"not JSON", b"[]", b"[" * 3000 + b"]" * 3000])
async def test_provider_response_must_be_a_decodable_json_object(content):
    async with httpx.AsyncClient(
        transport=httpx.MockTransport(lambda request: httpx.Response(200, content=content))
    ) as client:
        with pytest.raises(InvalidDecision):
            await _provider_json(client, "https://model.invalid/v1/models", "fixture")
