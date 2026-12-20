"""Live readiness uses one bounded catalog probe per configuration."""

import asyncio
from unittest.mock import AsyncMock

import httpx
import pytest

from app.agent import providers

MATCH = {"data": [{"id": "fixture"}]}


@pytest.fixture
def catalog(monkeypatch):
    monkeypatch.setenv("LLM_PROVIDER", "live")
    monkeypatch.setenv("LLM_BASE_URL", "https://provider.invalid/v1")
    monkeypatch.setenv("LLM_MODEL", "fixture")
    monkeypatch.setenv("LLM_API_KEY", "fixture-key")
    monkeypatch.delenv("LLM_REASONING_EFFORT", raising=False)
    monkeypatch.delenv("LLM_MAX_COMPLETION_TOKENS", raising=False)
    monkeypatch.setattr(providers, "_catalog", None)
    probe = AsyncMock(return_value=MATCH)
    monkeypatch.setattr(providers, "_provider_json", probe)
    return probe


async def test_success_expires_from_original_probe_even_with_regular_traffic(catalog, monkeypatch):
    now = 100
    monkeypatch.setattr(providers, "monotonic", lambda: now)
    assert await providers.provider_ready()
    now += providers.CATALOG_TTL_SECONDS - 1
    assert await providers.provider_ready()
    catalog.assert_awaited_once()
    now += 1
    catalog.return_value = {"data": []}
    assert not await providers.provider_ready()
    assert catalog.await_count == 2


@pytest.mark.parametrize(
    "failure",
    [httpx.ConnectError("offline"), TimeoutError(), providers.InvalidDecision(), {}, {"data": []}],
)
async def test_failed_check_is_retried_on_next_probe(catalog, failure):
    catalog.side_effect = [failure, MATCH]
    assert not await providers.provider_ready()
    assert await providers.provider_ready()
    assert catalog.await_count == 2


@pytest.mark.parametrize(
    "name,value",
    [
        ("LLM_BASE_URL", "https://other.invalid/v1"),
        ("LLM_MODEL", "other"),
        ("LLM_API_KEY", "rotated"),
        ("LLM_REASONING_EFFORT", "none"),
        ("LLM_MAX_COMPLETION_TOKENS", "128"),
    ],
)
async def test_configuration_change_invalidates_success(catalog, monkeypatch, name, value):
    assert await providers.provider_ready()
    monkeypatch.setenv(name, value)
    catalog.return_value = {"data": []}
    assert not await providers.provider_ready()
    assert catalog.await_count == 2


async def test_invalid_settings_and_demo_clear_success_without_network(catalog, monkeypatch):
    assert await providers.provider_ready()
    monkeypatch.setenv("LLM_MAX_COMPLETION_TOKENS", "invalid")
    assert not await providers.provider_ready()
    monkeypatch.delenv("LLM_MAX_COMPLETION_TOKENS")
    assert await providers.provider_ready()
    monkeypatch.setenv("LLM_PROVIDER", "demo")
    assert await providers.provider_ready()
    monkeypatch.setenv("LLM_PROVIDER", "live")
    assert await providers.provider_ready()
    assert catalog.await_count == 3


@pytest.mark.parametrize("success", [True, False])
async def test_concurrent_callers_share_probe_despite_one_cancellation(catalog, success):
    entered, release = asyncio.Event(), asyncio.Event()

    async def blocked(*args):
        entered.set()
        await release.wait()
        return MATCH if success else {"data": []}

    catalog.side_effect = blocked
    async with asyncio.timeout(2):
        first = asyncio.create_task(providers.provider_ready())
        await entered.wait()
        others = [asyncio.create_task(providers.provider_ready()) for _ in range(4)]
        await asyncio.sleep(0)
        first.cancel()
        with pytest.raises(asyncio.CancelledError):
            await first
        release.set()
        assert await asyncio.gather(*others) == [success] * 4
        catalog.assert_awaited_once()
        assert await providers.provider_ready() is success
        assert catalog.await_count == (1 if success else 2)


async def test_last_cancelled_waiter_closes_probe_and_allows_retry(catalog):
    entered, closed = asyncio.Event(), asyncio.Event()

    async def blocked(*args):
        entered.set()
        try:
            await asyncio.Event().wait()
        finally:
            closed.set()

    catalog.side_effect = blocked
    async with asyncio.timeout(2):
        caller = asyncio.create_task(providers.provider_ready())
        await entered.wait()
        caller.cancel()
        with pytest.raises(asyncio.CancelledError):
            await caller
        assert closed.is_set()
        catalog.side_effect = None
        assert await providers.provider_ready()
        assert catalog.await_count == 2


async def test_old_inflight_success_cannot_replace_new_configuration(catalog, monkeypatch):
    entered, release = asyncio.Event(), asyncio.Event()

    async def check(client, url, key):
        if key == "fixture-key":
            entered.set()
            await release.wait()
            return MATCH
        return {"data": []}

    catalog.side_effect = check
    async with asyncio.timeout(2):
        old = asyncio.create_task(providers.provider_ready())
        await entered.wait()
        monkeypatch.setenv("LLM_API_KEY", "rotated")
        assert not await providers.provider_ready()
        release.set()
        assert await old
        assert not await providers.provider_ready()
        assert catalog.await_count == 3
