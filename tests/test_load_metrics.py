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


async def test_populated_pagination_alternates_routes_and_matches_rosters() -> None:
    from scripts.calendar_benchmark import page_timings

    offsets: list[int] = []
    mismatch = False

    def page(request: httpx.Request) -> httpx.Response:
        params = request.url.params
        assert params["limit"] == "100"
        cursor = params.get("cursor")
        if cursor:
            assert cursor == "opaque" and "offset" not in params
        offset = 9700 if cursor or "start_at" in params else int(params.get("offset", "0"))
        offsets.append(-1 if cursor else offset)
        meetings = [
            {
                "title": f"History {number}",
                "members": [1, 2, 3, 5 if cursor and mismatch else 4],
            }
            for number in range(offset + 1, offset + 101)
        ]
        return httpx.Response(200, json={"appointments": meetings, "next_cursor": "opaque"})

    async with httpx.AsyncClient(transport=httpx.MockTransport(page)) as client:
        timings = await page_timings(client, "http://localhost", {}, samples=2)
        assert offsets == [9600, 0, 9700, -1, 9700, 9700, -1, 9700, 0, -1, 9700, 0, 9700]
        assert len(timings) == 4 and all(len(samples) == 2 for samples in timings.values())
        mismatch = True
        with pytest.raises(AssertionError, match="pages differ"):
            await page_timings(client, "http://localhost", {}, samples=1)


def test_database_metrics_fail_closed_on_lost_audit_or_stuck_transactions() -> None:
    from scripts.calendar_benchmark import verify_metrics

    counts = {
        "committed": 8,
        "replayed": 4,
        "conflicts": 4,
        "reads": 8,
        "completed": 4,
        "unfinished": 0,
        "deadlocks": 0,
        "idle_transactions": 0,
    }
    before = dict.fromkeys(counts, 2)
    after = {key: value + before[key] for key, value in counts.items()}
    after["idle_transactions"] = 0
    assert verify_metrics(before, after, 4, 2) == counts
    for key in counts:
        bad = after | {key: after[key] - 1 if counts[key] else after[key] + 1}
        with pytest.raises(AssertionError):
            verify_metrics(before, bad, 4, 2)


def test_populated_calendar_requires_private_result_and_context() -> None:
    from scripts.load_check import verify_calendar

    appointment = "89aad7c9-de93-46dd-a712-ae2926d82fd4"
    listing = f"Private calendar Sam (scheduled) · 13:00 · {appointment}"
    roster = "Attending: Sam (organizer)."
    verify_calendar("Sam", appointment, listing, roster)
    for body, follow_up in [
        ("No matching meetings.", roster),
        (listing + "\n" + listing, roster),
        (listing.replace("Sam", "Rahul"), roster),
        (listing, roster.replace("Sam", "Rahul")),
    ]:
        with pytest.raises(AssertionError):
            verify_calendar("Sam", appointment, body, follow_up)


def test_recovery_restores_dependency_even_after_assertion(monkeypatch: pytest.MonkeyPatch) -> None:
    from scripts import recovery

    monkeypatch.setenv("COMPOSE_PROJECT_NAME", "domesly-check-sample")
    run = Mock()
    monkeypatch.setattr(recovery.subprocess, "run", run)
    client = Mock()
    client.get.side_effect = [httpx.Response(200), httpx.Response(503)]
    with pytest.raises(AssertionError, match="probe failed"):
        recovery.exercise_dependency(
            client, "mcp", ["http://localhost"], Mock(side_effect=AssertionError("probe failed"))
        )
    assert [call.args[0] for call in run.call_args_list] == [
        ["docker", "compose", "stop", "mcp"],
        ["docker", "compose", "start", "mcp"],
    ]
    monkeypatch.setenv("COMPOSE_PROJECT_NAME", "domesly")
    with pytest.raises(SystemExit, match="isolate"):
        recovery.admin_sql("SELECT 1")
    with pytest.raises(SystemExit, match="isolate"):
        recovery.verify_backup()


@pytest.mark.parametrize("lanes", range(1, 6))
def test_batch_budget_respects_every_winners_quota(lanes):
    from scripts.load_check import batch_budget

    batches = batch_budget(lanes)
    assert 1 + batches * lanes * 4 <= 600
    assert ((batches + 1) // 2) * 3 <= 60
