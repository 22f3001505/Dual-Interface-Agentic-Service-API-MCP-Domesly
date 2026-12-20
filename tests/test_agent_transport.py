"""Exercise SDK task-group cancellation separately from caller deadlines."""

import asyncio
from uuid import uuid4

import httpx
import pytest

from app.agent.client import RemoteTools, ToolUnavailable


async def test_sdk_transport_failure_is_retryable(monkeypatch: pytest.MonkeyPatch) -> None:
    attempts = 0

    async def unavailable(self: httpx.AsyncHTTPTransport, request: httpx.Request) -> httpx.Response:
        nonlocal attempts
        attempts += 1
        raise httpx.ConnectError("Offline", request=request)

    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", unavailable)
    async with RemoteTools("test", uuid4(), uuid4()) as tools:
        for _ in range(2):
            with pytest.raises(ToolUnavailable):
                await tools.discover()
    assert attempts == 2


async def test_caller_can_cancel_pending_mcp_request(monkeypatch: pytest.MonkeyPatch) -> None:
    started = asyncio.Event()

    async def wait_forever(
        self: httpx.AsyncHTTPTransport, request: httpx.Request
    ) -> httpx.Response:
        started.set()
        await asyncio.Future()
        raise AssertionError("Request should be cancelled")

    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", wait_forever)

    async def discover() -> None:
        async with RemoteTools("test", uuid4(), uuid4()) as tools:
            await tools.discover()

    async with asyncio.timeout(2):
        task = asyncio.create_task(discover())
        await started.wait()
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
