"""Offline checks for the reviewer-facing end-to-end evaluator."""

import argparse
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock
from uuid import uuid4

import httpx
import pytest

from scripts import evaluate


@pytest.mark.parametrize(
    "wrong",
    ["http://public.example", "https://secret@demo.example", "https://demo.example/?key=value"],
)
def test_url_rejects_insecure_or_credential_bearing_targets(wrong):
    with pytest.raises(argparse.ArgumentTypeError):
        evaluate.base_url(wrong)


def test_custom_targets_never_automatically_receive_local_tokens(monkeypatch):
    monkeypatch.delenv("DOMESLY_TOKEN", raising=False)
    docker = Mock(return_value="local\n")
    monkeypatch.setattr(evaluate.subprocess, "check_output", docker)
    endpoint = evaluate.base_url("https://demo.example/agent/")
    assert endpoint == "https://demo.example/agent"
    with pytest.raises(evaluate.CheckFailed, match="DOMESLY_TOKEN"):
        evaluate.token_for(*evaluate.LOCAL[:2], endpoint)
    docker.assert_not_called()
    assert evaluate.token_for(*evaluate.LOCAL) == "local"
    monkeypatch.setenv("DOMESLY_TOKEN", "custom")
    assert evaluate.token_for(*evaluate.LOCAL[:2], endpoint) == "custom"
    docker.assert_called_once()


def test_transport_failure_omits_raw_content():
    request = httpx.Request("GET", "https://demo.example/api/v1/appointments?token=private")
    response = httpx.Response(401, text="private", request=request)
    exc = httpx.HTTPStatusError("private", request=request, response=response)
    assert (
        evaluate.diagnostic(ExceptionGroup("private", [exc])) == "HTTP 401 at /api/v1/appointments"
    )


@pytest.mark.parametrize("wrong_target", [True, False])
async def test_clarification_cannot_cancel_an_unrelated_meeting(wrong_target):
    appointment, proposal = str(uuid4()), str(uuid4())
    prompts = []
    events = [
        ("get_appointment", "ok"),
        ("cancel_appointment", "proposed"),
        ("cancel_appointment", "committed"),
    ]

    def respond(request):
        if request.url.path.endswith("/conversations"):
            return httpx.Response(201, json={"id": str(uuid4())})
        if request.url.path.endswith("/runs"):
            return httpx.Response(
                200,
                json=[
                    {"turn_id": i, "event": {"tool": tool, "status": status}}
                    for i, (tool, status) in enumerate(events)
                ],
            )
        payload = json.loads(request.content)
        prompts.append(payload)
        target = str(uuid4()) if wrong_target else appointment
        replies = [f"Fixture {appointment}", f"Cancel {target}", f"Meeting cancelled {appointment}"]
        index = len(prompts) - 1
        return httpx.Response(
            200,
            json={
                "turn_id": index,
                "reply": replies[index],
                "status": "completed",
                "proposal_id": proposal if index == 1 else None,
            },
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as http:
        check = evaluate.check_agent(
            http, "https://demo.example/agent/api/v1", appointment, "Fixture"
        )
        if wrong_target:
            with pytest.raises(evaluate.CheckFailed, match="preview"):
                await check
            assert len(prompts) == 2
        else:
            await check
            assert prompts[-1] == {"message": "Yes.", "proposal_id": proposal}


async def test_failed_replay_cleans_up_only_the_synthetic_version():
    appointment = str(uuid4())
    requests = []

    async def tool(name, args):
        if name == "get_appointment":
            return SimpleNamespace(isError=True, structuredContent={"error": {"code": "not_found"}})
        assert name == "book_appointment"
        saved = {"id": appointment, "title": args["title"], "version": 1}
        return SimpleNamespace(isError=False, structuredContent={"ok": True, "data": saved})

    session = AsyncMock()
    session.list_tools.return_value = SimpleNamespace(
        tools=[
            SimpleNamespace(name=name)
            for name in ("book_appointment", "get_appointment", "cancel_appointment")
        ]
    )
    session.call_tool.side_effect = tool

    def respond(request):
        requests.append(request)
        return httpx.Response(200, json={"status": "cancelled"})

    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as http:
        with pytest.raises(evaluate.CheckFailed, match="replay"):
            await evaluate.exercise(http, session, "https://demo.example/api/v1", "unused")
    assert len(requests) == 2
    assert requests[-1].url.path == f"/api/v1/appointments/{appointment}/cancel"
    assert requests[-1].url.params["expected_version"] == "1"
