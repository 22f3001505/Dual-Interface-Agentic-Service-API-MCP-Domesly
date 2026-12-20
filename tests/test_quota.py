"""Exercise the shared admission decision and the local outage limit."""

from contextlib import asynccontextmanager
from unittest.mock import AsyncMock, Mock
from uuid import uuid4

import httpx
import pytest
from starlette.applications import Starlette
from starlette.responses import Response
from starlette.routing import Route

from app import auth, quota


@pytest.mark.parametrize(
    "service,role,cap", [("agent", "agent", 60), ("api", "writer", 600), ("mcp", "writer", 600)]
)
@pytest.mark.parametrize("allowed", [True, False, None])
async def test_quota_admission(monkeypatch, service, role, cap, allowed):
    user = uuid4()
    conn = AsyncMock()
    row = Mock()
    row.scalar_one_or_none.return_value = True if allowed else None
    conn.exec_driver_sql.return_value = row

    @asynccontextmanager
    async def tx(who, actor):
        assert (who, actor) == (role, user)
        yield conn
        if allowed is None:
            raise OSError

    monkeypatch.setattr(quota.db, "transaction", tx)
    assert await quota.admit(service, user) is allowed
    conn.exec_driver_sql.assert_awaited_once_with(
        quota.ADMIT, {"actor": user, "service": service, "cap": cap}
    )


async def test_losing_writer_keeps_local_consumption(monkeypatch):
    actor = uuid4()
    monkeypatch.setattr(auth, "authenticate", lambda headers: (actor, "local"))
    monkeypatch.setattr(quota, "admit", AsyncMock(side_effect=[True] * 59 + [None, None, False]))

    async def empty(request):
        return Response(status_code=204)

    app = auth.Boundary(Starlette(routes=[Route("/", empty)]), "agent")
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://testserver"
    ) as client:
        for _ in range(60):
            assert (await client.get("/")).status_code == 204
        assert (await client.get("/")).status_code == 429
        assert (await client.get("/")).status_code == 429
