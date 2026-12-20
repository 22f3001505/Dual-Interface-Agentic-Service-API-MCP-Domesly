"""Black-box HTTP tests against the running Compose stack and PostgreSQL."""

import asyncio
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID, uuid4

import httpx
import pytest

pytestmark = pytest.mark.integration


@pytest.fixture
async def api(api_url: str, headers: dict[str, str]) -> AsyncIterator[httpx.AsyncClient]:
    async with httpx.AsyncClient(
        base_url=f"{api_url}/", headers=headers, trust_env=False, timeout=10
    ) as client:
        yield client


@pytest.fixture
def start() -> datetime:
    # Keep each workflow independent of prior runs and of the live agent demo.
    return datetime(2100, 1, 1, tzinfo=UTC) + timedelta(hours=6 * (uuid4().int % 140_000))


def key() -> dict[str, str]:
    return {"Idempotency-Key": str(uuid4())}


def window(start: datetime) -> dict[str, str]:
    return {
        "start_at": start.isoformat(),
        "end_at": (start + timedelta(minutes=30)).isoformat(),
        "timezone": "UTC",
    }


def booking(start: datetime, *guests: str) -> dict[str, Any]:
    return {"title": "Planning", **window(start), "member_ids": list(guests)}


def success(response: httpx.Response, code: int = 200) -> dict[str, Any]:
    assert response.status_code == code, response.text
    return response.json()


def rejected(response: httpx.Response, status: int, code: str) -> None:
    assert response.status_code == status, response.text
    assert response.json()["error"]["code"] == code


async def test_competing_organizers_cannot_double_book_a_shared_guest(
    api: httpx.AsyncClient,
    start: datetime,
    other_headers: dict[str, str],
    user_ids: dict[str, str],
) -> None:
    actors = [{}, other_headers]
    shared = user_ids["Rahul"]
    responses = await asyncio.gather(
        *(
            api.post("appointments", json=booking(start, shared), headers=auth | key())
            for auth in actors
        )
    )
    assert sorted(r.status_code for r in responses) == [201, 409]
    winner = next(i for i, r in enumerate(responses) if r.status_code == 201)
    loser = 1 - winner
    rejected(responses[loser], 409, "conflict")
    # The losing transaction must not leave behind a slot for its own organizer.
    free = await api.post("availability/check", json=window(start), headers=actors[loser])
    assert success(free) == {"available": True}
    busy = await api.post(
        "availability/check",
        json={**window(start), "member_ids": [shared]},
        headers=actors[loser],
    )
    assert success(busy) == {"available": False}
    adjacent = await api.post(
        "appointments",
        json=booking(start + timedelta(minutes=30), shared),
        headers=actors[loser] | key(),
    )
    for actor, booked in [(winner, responses[winner]), (loser, adjacent)]:
        path = f"appointments/{success(booked, 201)['id']}/cancel"
        assert success(await api.post(path, headers=actors[actor] | key()))["status"] == "cancelled"


async def test_concurrent_idempotency_and_actor_scope(
    api: httpx.AsyncClient, start: datetime, other_headers: dict[str, str]
) -> None:
    operation = key()
    body = booking(start)
    responses = await asyncio.gather(
        *(api.post("appointments", json=body, headers=operation) for _ in range(4))
    )
    original = success(responses[0], 201)
    assert all(success(response, 201) == original for response in responses)
    path = f"appointments/{original['id']}"
    assert len(success(await api.get(f"{path}/history"))["events"]) == 1
    changed = await api.post("appointments", json=body | {"title": "Changed"}, headers=operation)
    rejected(changed, 409, "idempotency_conflict")
    lookup = f"operations/{operation['Idempotency-Key']}"
    assert success(await api.get(lookup))["result"] == original
    rejected(await api.get(lookup, headers=other_headers), 404, "not_found")
    # A different actor may use the same UUID independently.
    independent = await api.post("appointments", json=body, headers=other_headers | operation)
    other_id = success(independent, 201)["id"]
    assert other_id != original["id"]
    assert success(await api.get(lookup, headers=other_headers))["result"]["id"] == other_id
    success(await api.post(f"appointments/{other_id}/cancel", headers=other_headers | key()))
    success(await api.post(f"{path}/cancel", headers=key()))
    # A late retry returns the original snapshot without reopening the meeting.
    assert success(await api.post("appointments", json=body, headers=operation), 201) == original
    assert success(await api.get(path))["status"] == "cancelled"


async def test_failed_move_preserves_every_slot_and_leaves_no_committed_operation(
    api: httpx.AsyncClient, start: datetime, other_headers: dict[str, str], user_ids: dict[str, str]
) -> None:
    shared = user_ids["Priya"]
    later = start + timedelta(hours=1)
    a = success(await api.post("appointments", json=booking(start, shared), headers=key()), 201)
    b = success(
        await api.post("appointments", json=booking(later, shared), headers=other_headers | key()),
        201,
    )
    path = f"appointments/{a['id']}"
    move = key()
    rejected(
        await api.patch(f"{path}/reschedule", json=window(later), headers=move), 409, "conflict"
    )
    assert success(await api.get(path)) == a
    rejected(await api.get(f"operations/{move['Idempotency-Key']}"), 404, "not_found")
    assert len(success(await api.get(f"{path}/history"))["events"]) == 1

    async def free(at: datetime, auth: dict[str, str], guests: list[str]) -> bool:
        response = await api.post(
            "availability/check", json={**window(at), "member_ids": guests}, headers=auth
        )
        return success(response)["available"]

    assert not await free(start, {}, [])
    assert not await free(start, other_headers, [shared])
    assert await free(later, {}, [])
    success(await api.post(f"appointments/{b['id']}/cancel", headers=other_headers | key()))
    # An aborted transaction releases the key as well as rolling back the slots.
    moved = success(await api.patch(f"{path}/reschedule", json=window(later), headers=move))
    assert moved["id"] == a["id"] and moved["version"] == 2 and moved["members"] == a["members"]
    assert await free(start, {}, [shared])
    assert not await free(later, other_headers, [shared])
    stale = await api.post(f"{path}/cancel", params={"expected_version": 1}, headers=key())
    rejected(stale, 409, "version_conflict")
    success(await api.post(f"{path}/cancel", params={"expected_version": 2}, headers=key()))
    assert await free(later, other_headers, [shared])
    rejected(await api.post(f"{path}/cancel", headers=key()), 409, "invalid_state")
    rejected(
        await api.patch(f"{path}/reschedule", json=window(start), headers=key()),
        409,
        "invalid_state",
    )
    events = success(await api.get(f"{path}/history"))["events"]
    assert [event["version"] for event in events] == [3, 2, 1]
    assert events[1]["changes"]["before"]["start_at"] == a["start_at"]
    assert events[1]["changes"]["after"]["start_at"] == moved["start_at"]


async def test_membership_visibility_role_changes_and_conflicts(
    api: httpx.AsyncClient, start: datetime, other_headers: dict[str, str], user_ids: dict[str, str]
) -> None:
    original = success(await api.post("appointments", json=booking(start), headers=key()), 201)
    clash = success(
        await api.post("appointments", json=booking(start), headers=other_headers | key()), 201
    )
    path = f"appointments/{original['id']}"
    members = f"{path}/members"
    guest = {"user_id": user_ids["Sam"]}
    member = f"{members}/{guest['user_id']}"
    rejected(await api.get(path, headers=other_headers), 404, "not_found")
    rejected(await api.post(f"{path}/cancel", headers=other_headers | key()), 404, "not_found")
    rejected(await api.post(members, json=guest, headers=key()), 409, "conflict")
    assert success(await api.get(path)) == original
    success(await api.post(f"appointments/{clash['id']}/cancel", headers=other_headers | key()))
    added = success(await api.post(members, json=guest, headers=key()))
    assert success(await api.get(path, headers=other_headers)) == added
    rejected(await api.post(members, json=guest, headers=key()), 409, "invalid_state")
    rejected(await api.post(f"{path}/cancel", headers=other_headers | key()), 403, "forbidden")
    rejected(await api.delete(member, headers=other_headers | key()), 403, "forbidden")
    rejected(
        await api.delete(f"{members}/{user_ids['Alice']}", headers=key()), 409, "invalid_state"
    )
    rejected(await api.patch(member, json={"role": "organizer"}, headers=key()), 422, "validation")
    updated = success(await api.patch(member, json={"role": "optional"}, headers=key()))
    assert updated["members"][1]["role"] == "optional"
    visible = success(await api.get(members, headers=other_headers))
    assert visible["members"] == updated["members"]
    assert not success(
        await api.post("availability/check", json=window(start), headers=other_headers)
    )["available"]
    removed = success(await api.delete(member, headers=key()))
    assert removed["members"] == original["members"]
    assert success(await api.post("availability/check", json=window(start), headers=other_headers))[
        "available"
    ]
    for resource in (path, members, f"{path}/history"):
        rejected(await api.get(resource, headers=other_headers), 404, "not_found")
    rejected(await api.delete(member, headers=key()), 404, "not_found")
    success(await api.post(f"{path}/cancel", headers=key()))


async def test_bound_text_and_calendar_filters(api: httpx.AsyncClient, start: datetime) -> None:
    literal = "O'Hara'); SELECT 'literal'; --"
    for term in (literal, "%", "_", "' OR '1'='1"):
        assert success(await api.get("users", params={"query": term})) == {"users": []}
    assert success(await api.get("users", params={"query": "rahul"}))["users"][0]["name"] == "Rahul"
    appointments = []
    for minutes in (0, 30):
        body = booking(start + timedelta(minutes=minutes)) | {"title": literal}
        created = success(await api.post("appointments", json=body, headers=key()), 201)
        assert created["title"] == literal
        appointments.append(created)
    filters = {
        "start_at": (start + timedelta(minutes=5)).isoformat(),
        "end_at": (start + timedelta(minutes=35)).isoformat(),
        "status": "scheduled",
    }
    page = success(await api.get("appointments", params=filters))
    assert page["appointments"] == appointments
    second = success(await api.get("appointments", params=filters | {"offset": 1, "limit": 1}))
    assert second["appointments"] == appointments[1:]
    for item in appointments:
        path = f"appointments/{item['id']}"
        assert (
            literal
            not in success(await api.get(f"{path}/history"))["events"][0]["changes"].values()
        )
        success(await api.post(f"{path}/cancel", headers=key()))
    assert success(await api.get("appointments", params=filters))["appointments"] == []


async def test_noop_reschedule_does_not_invalidate_a_pending_version(
    api: httpx.AsyncClient, start: datetime
) -> None:
    local = booking(start) | {"timezone": "Asia/Kolkata"}
    original = success(await api.post("appointments", json=local, headers=key()), 201)
    path = f"appointments/{original['id']}"
    for schedule in (
        window(start) | {"timezone": "Asia/Kolkata"},
        {field: original[field] for field in window(start)},
    ):
        edit = key()
        same = await api.patch(f"{path}/reschedule?expected_version=1", headers=edit, json=schedule)
        rejected(same, 409, "invalid_state")
        rejected(await api.get(f"operations/{edit['Idempotency-Key']}"), 404, "not_found")
    assert success(await api.get(path)) == original
    assert len(success(await api.get(path + "/history"))["events"]) == 1

    # Changing only the calendar timezone remains a meaningful edit.
    changed = success(
        await api.patch(f"{path}/reschedule?expected_version=1", headers=key(), json=window(start))
    )
    assert changed["version"] == 2 and changed["timezone"] == "UTC"
    success(await api.post(f"{path}/cancel", headers=key()))


async def test_auth_validation_and_request_bounds(api: httpx.AsyncClient, start: datetime) -> None:
    no_auth = api.build_request("GET", "appointments")
    del no_auth.headers["Authorization"]
    missing = await api.send(no_auth)
    rejected(missing, 401, "unauthorized")
    assert missing.headers["WWW-Authenticate"] == "Bearer"
    invalid = await api.get("appointments", headers={"Authorization": "Bearer do-not-log"})
    rejected(invalid, 401, "unauthorized")
    assert "do-not-log" not in invalid.text
    assert UUID(invalid.headers["X-Request-ID"])
    rejected(await api.post("appointments", json=booking(start)), 422, "validation")
    rejected(await api.get("appointments/not-a-uuid"), 422, "validation")
    rejected(await api.get("appointments", params={"limit": 101}), 422, "validation")
    rejected(await api.get("appointments", params={"offset": -1}), 422, "validation")
    invalid_fields = {
        "title": "",
        "timezone": "Nowhere/Invalid",
        "organizer_id": str(uuid4()),
        "start_at": "do-not-log",
    }
    for field, value in invalid_fields.items():
        response = await api.post(
            "appointments", json=booking(start) | {field: value}, headers=key()
        )
        rejected(response, 422, "validation")
        assert "do-not-log" not in response.text
    unknown = await api.post("appointments", json=booking(start, str(uuid4())), headers=key())
    rejected(unknown, 404, "not_found")
    past = await api.post(
        "appointments", json=booking(start.replace(year=2001, day=1)), headers=key()
    )
    rejected(past, 422, "validation")
    oversized = await api.post("appointments", content=b"x" * 65537, headers=key())
    rejected(oversized, 413, "body_too_large")


async def test_organizer_is_implicit_in_availability_and_booking(api, start, user_ids):
    args = {**window(start), "member_ids": [user_ids["Alice"]]}
    availability = await api.post("availability/check", json=args)
    booking = await api.post("appointments", json={**args, "title": "Test"}, headers=key())
    rejected(availability, 422, "validation")
    rejected(booking, 422, "validation")
    assert availability.json() == booking.json()


async def test_ambiguous_preconditions_cannot_cancel_or_consume_a_retry_key(
    api: httpx.AsyncClient, start: datetime
) -> None:
    original = success(await api.post("appointments", json=booking(start), headers=key()), 201)
    path = f"appointments/{original['id']}"
    retry = str(uuid4())
    header = [("Idempotency-Key", retry)]
    for query, body, headers in [
        ("expected_version=1.0", {}, header),
        ("expected_version=2&expected_version=1", {}, header),
        ("expected_vesion=2", {}, header),
        ("", {"expected_version": 2}, header),
        ("", {}, [*header, ("Idempotency-Key", str(uuid4()))]),
    ]:
        response = await api.post(f"{path}/cancel", params=query, json=body, headers=headers)
        rejected(response, 422, "validation")
        assert success(await api.get(path)) == original
        rejected(await api.get(f"operations/{retry}"), 404, "not_found")
    assert len(success(await api.get(f"{path}/history"))["events"]) == 1
    confirmed = await api.post(f"{path}/cancel?expected_version=1", json={}, headers=header)
    assert success(confirmed)["status"] == "cancelled"


async def test_range_filter_keeps_an_eight_hour_overlap_and_excludes_an_adjacent_end(api, start):
    end = start + timedelta(hours=8)
    body = booking(start) | {"end_at": end.isoformat()}
    item = success(await api.post("appointments", json=body, headers=key()), 201)
    try:
        for left, expected in [(end - timedelta(microseconds=1), [item]), (end, [])]:
            params = {
                "start_at": left.isoformat(),
                "end_at": (end + timedelta(minutes=1)).isoformat(),
                "status": "scheduled",
            }
            actual = success(await api.get("appointments", params=params))
            assert actual["appointments"] == expected
    finally:
        success(await api.post(f"appointments/{item['id']}/cancel", headers=key()))
