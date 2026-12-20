"""Deterministic checks for the load harness without Docker or real network requests."""

import asyncio
from unittest.mock import AsyncMock, Mock

import httpx
import pytest

from scripts.load_check import Requests, Usage, latency, main, monitor, record_sample


def test_inclusive_latency_percentiles() -> None:
    assert latency([42.0]) == "n=1 p50=42.0 p95=42.0 p99=42.0 max=42.0 ms"
    assert latency([100.0, 0.0, 50.0]) == "n=3 p50=50.0 p95=95.0 p99=99.0 max=100.0 ms"


def test_stats_formats_and_unsupported_samples() -> None:
    usage = {"api": Usage()}
    for row in ("garbage", "0% 0B / 0B", "0% 200XB / 4GiB", "1..2% 1MiB / 4GiB"):
        record_sample(f"domesly-check-test-api-1 {row}", usage)
    record_sample("domesly-check-test-unknown-1 5% 20MiB / 4GiB", usage)
    assert "unavailable" in usage["api"].summary()
    for row in ("0% 512KiB", "14.50% 100MiB", "205% 1.5GiB"):
        record_sample(f"\x1b[2Jdomesly-check-test-api-1 {row} / 4GiB", usage)
    assert usage["api"].cpu == [0, 14.5, 205]
    assert usage["api"].memory == [0.5, 100, 1536]
    assert usage["api"].summary() == (
        "n=3 CPU mean=73.17% max=205.00% memory first=0.5 min=0.5 "
        "mean=545.5 max=1536.0 last=1536.0 MiB"
    )


async def test_peak_http_concurrency_and_failures() -> None:
    requests = Requests()

    async def send(request: httpx.Request) -> httpx.Response:
        await asyncio.sleep(0)
        if request.url.path == "/timeout":
            raise httpx.ReadTimeout("timeout")
        return httpx.Response(200)

    async with httpx.AsyncClient(
        base_url="http://localhost", transport=httpx.MockTransport(send)
    ) as client:
        await asyncio.gather(
            requests.measure(client.get("/api/v1/appointments")),
            requests.measure(client.post("/api/v1/conversations/123/messages")),
        )
        with pytest.raises(httpx.ReadTimeout):
            await requests.measure(client.get("/timeout"))
    assert requests.active == 0 and requests.peak == 2
    assert len(requests.rest) == len(requests.agent) == 1


async def test_monitor_cleanup_on_error(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("COMPOSE_PROJECT_NAME", "domesly-check-abc")
    stream = asyncio.StreamReader()
    stream.feed_data(b"domesly-check-abc-mcp-1 7.25% 110MiB / 4GiB\n")
    stream.feed_eof()
    process = Mock(stdout=stream, returncode=None, wait=AsyncMock())
    launch = AsyncMock(return_value=process)
    monkeypatch.setattr(asyncio, "create_subprocess_exec", launch)
    with pytest.raises(RuntimeError, match="load failed"):
        async with monitor() as usage:
            raise RuntimeError("load failed")
    process.kill.assert_called_once()
    process.wait.assert_awaited_once()
    assert launch.await_args is not None
    assert "domesly-check-abc-mcp-1" in launch.await_args.args
    assert usage["mcp"].memory == [110]


async def test_monitor_unavailable(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("COMPOSE_PROJECT_NAME", "domesly-check-abc")
    monkeypatch.setattr(asyncio, "create_subprocess_exec", AsyncMock(side_effect=OSError))
    async with monitor() as usage:
        assert all("unavailable" in sample.summary() for sample in usage.values())


async def test_rejects_unisolated_or_invalid_load(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("COMPOSE_PROJECT_NAME", "domesly")
    with pytest.raises(SystemExit, match="isolate"):
        await main(seconds=2)
    monkeypatch.setenv("COMPOSE_PROJECT_NAME", "domesly-check-abc")
    for seconds, lanes in ((1, 1), (5, 0), (5, 6)):
        with pytest.raises(SystemExit, match="lanes"):
            await main(seconds=seconds, lanes=lanes)
