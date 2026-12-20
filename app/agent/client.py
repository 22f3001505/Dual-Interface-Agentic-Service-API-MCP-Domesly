"""Authenticated, stateless MCP transport. Never forward provider credentials."""

import asyncio
import os
from collections.abc import AsyncIterator
from contextlib import AsyncExitStack, asynccontextmanager, suppress
from contextvars import ContextVar
from types import TracebackType
from uuid import UUID

import httpx
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client
from mcp.types import Tool
from starlette.types import ASGIApp

from app.agent.turn import Action, Data

# A co-hosted request still goes through the SDK, authenticated HTTP
# middleware and JSON-RPC transport. Compose uses its normal network URL.
local_mcp: ContextVar[ASGIApp | None] = ContextVar("local_mcp", default=None)


def mcp_endpoint() -> tuple[str, httpx.ASGITransport | None]:
    hosted = local_mcp.get()
    if hosted is not None:
        return "http://mcp:8080/mcp", httpx.ASGITransport(app=hosted)
    return os.getenv("MCP_URL", "http://localhost:8001/mcp"), None


class ToolUnavailable(Exception):
    """The result could not be verified. A mutation might have committed."""


class RemoteTools:
    def __init__(self, token: str, correlation_id: UUID, conversation_id: UUID) -> None:
        self.url, self.http_transport = mcp_endpoint()
        self.headers = {
            "Authorization": f"Bearer {token}",
            "X-Correlation-ID": str(correlation_id),
            "X-Conversation-ID": str(conversation_id),
        }
        self._transport = AsyncExitStack()
        self._active: ClientSession | None = None

    async def __aenter__(self) -> "RemoteTools":
        return self

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        await self._disconnect()

    async def _disconnect(self) -> None:
        self._active = None
        # Cleanup errors must not hide a verified business result.
        with suppress(Exception):
            await self._transport.aclose()

    async def _connect(self) -> ClientSession:
        http = await self._transport.enter_async_context(
            httpx.AsyncClient(
                headers=self.headers, timeout=10, trust_env=False, transport=self.http_transport
            )
        )
        read, write, _ = await self._transport.enter_async_context(
            streamable_http_client(self.url, http_client=http)
        )
        session = await self._transport.enter_async_context(ClientSession(read, write))
        await session.initialize()
        return session

    @asynccontextmanager
    async def _session(self) -> AsyncIterator[ClientSession]:
        # Reuse discovery's connection for the rest of this actor's turn. A failed
        # transport is discarded so reconciliation can open a fresh connection.
        try:
            if self._active is None:
                self._active = await self._connect()
            yield self._active
        except asyncio.CancelledError as exc:
            # An SDK transport failure cancels the task hosting its AnyIO
            # scopes. Unwinding those scopes retracts only their own cancels.
            # A caller cancellation or timeout stays pending and must propagate.
            task = asyncio.current_task()
            pending = task.cancelling() if task else 0
            await self._disconnect()
            if pending and task and not task.cancelling():
                raise ToolUnavailable from exc
            raise
        except Exception as exc:
            # SDK task groups wrap transport and protocol failures in ExceptionGroup.
            await self._disconnect()
            raise ToolUnavailable from exc

    async def discover(self) -> dict[str, Tool]:
        async with self._session() as session:
            return {tool.name: tool for tool in (await session.list_tools()).tools}

    async def call(self, action: Action) -> Data:
        async with self._session() as session:
            result = await session.call_tool(action.name, action.arguments)
            data = result.structuredContent
            if not data or (result.isError and data.get("ok") is not False):
                raise ToolUnavailable
            return data
