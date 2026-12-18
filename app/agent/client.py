"""Authenticated, stateless MCP transport. Never forward provider credentials."""

import os
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from uuid import UUID

import httpx
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client
from mcp.types import Tool

from app.agent.providers import Action, Data


class ToolUnavailable(Exception):
    """The result could not be verified. A mutation might have committed."""


class RemoteTools:
    def __init__(self, token: str, correlation_id: UUID, conversation_id: UUID) -> None:
        self.url = os.getenv("MCP_URL", "http://localhost:8001/mcp")
        self.headers = {
            "Authorization": f"Bearer {token}",
            "X-Correlation-ID": str(correlation_id),
            "X-Conversation-ID": str(conversation_id),
        }

    @asynccontextmanager
    async def _session(self) -> AsyncIterator[ClientSession]:
        # A fresh transport also allows reconciliation after a broken write connection.
        try:
            async with (
                httpx.AsyncClient(headers=self.headers, timeout=10, trust_env=False) as http,
                streamable_http_client(self.url, http_client=http) as (read, write, _),
                ClientSession(read, write) as session,
            ):
                await session.initialize()
                yield session
        except Exception as exc:
            # SDK task groups wrap transport and protocol failures in ExceptionGroup.
            # Cancellation (BaseException) must propagate to the request owner.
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
