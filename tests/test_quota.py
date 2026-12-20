"""Exercise the shared admission decision and the local outage limit."""

import asyncio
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


@pytest.mark.parametrize("failure", [TimeoutError(), quota.PoolTimeout()])
async def test_delayed_quota_does_not_dispatch_or_use_local_allowance(monkeypatch, failure):
    actor = uuid4()
    monkeypatch.setattr(auth, "authenticate", lambda headers: (actor, "local"))

    @asynccontextmanager
    async def stalled(role, user):
        conn = AsyncMock()
        conn.exec_driver_sql.side_effect = failure
        yield conn

    monkeypatch.setattr(quota.db, "transaction", stalled)
    dispatch = AsyncMock()
    app = auth.Boundary(dispatch, "api")
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://testserver"
    ) as client:
        response = await client.post("/")
    assert response.status_code == 503 and response.json()["error"]["code"] == "unavailable"
    assert not app.requests
    dispatch.assert_not_awaited()


async def test_only_same_actor_admissions_wait_and_handlers_can_overlap(monkeypatch):
    first, other = uuid4(), uuid4()
    waiting, allow, release = asyncio.Event(), asyncio.Event(), asyncio.Event()
    dispatched = asyncio.Event()
    calls = []

    async def admit(service, actor):
        calls.append(actor)
        if len(calls) == 1:
            waiting.set()
            await allow.wait()
        return True

    async def handler(request):
        if request.state.actor_id == first:
            if dispatched.is_set():
                release.set()
            dispatched.set()
            await release.wait()
        return Response(status_code=204)

    monkeypatch.setattr(
        auth, "authenticate", lambda headers: (first if "x-first" in headers else other, "local")
    )
    monkeypatch.setattr(quota, "admit", admit)
    app = auth.Boundary(Starlette(routes=[Route("/", handler)]), "api")
    async with (
        httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://testserver"
        ) as client,
        asyncio.timeout(2),
        asyncio.TaskGroup() as tasks,
    ):
        one = tasks.create_task(client.get("/", headers={"x-first": "1"}))
        await waiting.wait()
        two = tasks.create_task(client.get("/", headers={"x-first": "1"}))
        await asyncio.sleep(0)
        assert (await client.get("/")).status_code == 204
        assert calls == [first, other]
        allow.set()
    assert one.result().status_code == two.result().status_code == 204
    assert calls == [first, other, first]
