"""Check that both generated contracts stay aligned as scheduling evolves."""

from uuid import uuid4

import httpx
import pytest
from jsonschema import Draft202012Validator

from app import api, auth, mcp_server, schemas


async def test_openapi_and_mcp_contracts_match() -> None:
    spec = api.app.openapi()
    operations = {
        operation["operationId"].split("_api_v1_")[0]: operation
        for path, methods in spec["paths"].items()
        if path.startswith("/api/v1/")
        for operation in methods.values()
    }
    tools = {tool.name: tool for tool in await mcp_server.list_tools()}
    assert operations.keys() == tools.keys() == schemas.INPUTS.keys()

    for name, operation in operations.items():
        assert operation["security"] == [{"HTTPBearer": []}]
        fields = set()
        for parameter in operation.get("parameters", []):
            if parameter["in"] == "header":
                assert parameter["name"] == "Idempotency-Key"
                assert parameter["required"] and name in schemas.MUTATIONS
                fields.add("operation_id")
            else:
                fields.add(parameter["name"])
        if "requestBody" in operation:
            body = operation["requestBody"]["content"]["application/json"]["schema"]
            model = spec["components"]["schemas"][body["$ref"].split("/")[-1]]
            fields.update(model["properties"])
        assert fields == set(tools[name].inputSchema["properties"])

        status = "201" if name == "book_appointment" else "200"
        response = operation["responses"][status]["content"]["application/json"]["schema"]
        assert response["$ref"].endswith("/" + schemas.OUTPUTS[name].__name__)
        assert "422" in operation["responses"]


async def test_mcp_schema_requires_verified_data_or_an_error() -> None:
    tool = next(t for t in await mcp_server.list_tools() if t.name == "get_appointment")
    assert tool.outputSchema is not None
    validator = Draft202012Validator(tool.outputSchema)
    assert not validator.is_valid({"ok": True, "data": {}, "error": None})
    assert not validator.is_valid({"ok": False, "data": {}, "error": None})
    assert validator.is_valid(
        {"ok": False, "data": {}, "error": {"code": "not_found", "message": "Not found"}}
    )


async def test_rest_validation_is_bounded_and_private(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(auth, "authenticate", lambda _: (uuid4(), "test"))
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=api.app), base_url="http://testserver/api/v1"
    ) as client:
        for query in ("limit=101", "offset=10001", "private-data=true", "limit=private-data"):
            result = await client.get("appointments?" + query)
            assert result.status_code == 422
            assert result.json()["error"]["code"] == "validation"
            assert "private-data" not in result.text
        invalid = await client.post(
            f"appointments/{uuid4()}/cancel", headers={"Idempotency-Key": "private-data"}
        )
        assert invalid.status_code == 422 and "private-data" not in invalid.text
        assert "Idempotency-Key" in invalid.json()["error"]["message"]


async def test_unknown_route_fields_and_http_failures_use_the_shared_envelope(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from unittest.mock import AsyncMock

    monkeypatch.setattr(auth, "authenticate", lambda _: (uuid4(), "test"))
    execute = AsyncMock()
    monkeypatch.setattr(api.scheduling, "execute", execute)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=api.app), base_url="http://testserver/api/v1/"
    ) as client:
        item = f"appointments/{uuid4()}"
        for path in (
            item + "?private=true",
            item + "/members?limit=0",
            item + "/history?offset=999",
            item + "/history?limit=101",
            item + "/history?before_version=0",
            item + "/history?before_version=1.5",
            item + "/history?before_version=2147483648",
            f"operations/{uuid4()}?offset=1",
            "appointments?cursor=private",
            "users?query=Alice&private=true",
        ):
            result = await client.get(path)
            assert result.status_code == 422
            assert result.json()["error"]["code"] == "validation"
            assert "private" not in result.text
        missing = await client.get("private")
        assert missing.status_code == 404 and missing.json()["error"]["code"] == "not_found"
        assert "private" not in missing.text
        wrong_method = await client.put(item + "/members")
        assert wrong_method.status_code == 405
        assert wrong_method.json()["error"]["code"] == "method_not_allowed"
        assert set(wrong_method.headers["Allow"].split(", ")) == {"GET", "POST"}
        execute.assert_not_awaited()


def test_http_adapter_does_not_load_the_agent_or_mcp_sdk() -> None:
    import subprocess
    import sys

    subprocess.run(
        [
            sys.executable,
            "-c",
            "import sys, app.api; assert 'app.agent' not in sys.modules and 'mcp' not in sys.modules",
        ],
        check=True,
    )


def test_release_version_matches_both_specs_and_lockfile() -> None:
    import tomllib
    from pathlib import Path

    from app.agent import main

    project = tomllib.loads(Path("pyproject.toml").read_text())["project"]
    locked = tomllib.loads(Path("uv.lock").read_text())["package"]
    version = next(pkg["version"] for pkg in locked if pkg["name"] == project["name"])
    assert project["version"] == version == mcp_server.server.version
    assert main.app.openapi()["info"]["version"] == version == api.app.openapi()["info"]["version"]


async def test_discovery_is_isolated_and_output_validation_hides_bad_values() -> None:
    tools = await mcp_server.list_tools()
    first = tools[0]
    first.inputSchema.clear()
    assert first.outputSchema
    first.outputSchema.clear()
    fresh = (await mcp_server.list_tools())[0]
    assert fresh.inputSchema and fresh.outputSchema
    invalid = schemas.Result(ok=True, data={"title": "do not disclose"})
    with pytest.raises(ValueError, match="^Unexpected tool response$"):
        mcp_server._response(fresh.name, invalid)


@pytest.mark.parametrize("missing_request", [False, True])
async def test_mcp_transport_never_relays_invalid_results(
    monkeypatch: pytest.MonkeyPatch, missing_request: bool
) -> None:
    from types import SimpleNamespace
    from unittest.mock import AsyncMock

    state = SimpleNamespace(
        actor_id=uuid4(), request_id=uuid4(), correlation_id=uuid4(), conversation_id=None
    )
    request = None if missing_request else SimpleNamespace(state=state)
    fake_server = SimpleNamespace(request_context=SimpleNamespace(request=request))
    monkeypatch.setattr(mcp_server, "server", fake_server)
    bad_result = schemas.Result(ok=True, data={"available": "private value"})
    execute = AsyncMock(return_value=bad_result)
    monkeypatch.setattr(mcp_server.scheduling, "execute", execute)
    response = await mcp_server.call_tool("check_availability", {})
    assert response.isError and response.structuredContent
    expected = "unauthorized" if missing_request else "unavailable"
    assert response.structuredContent["error"]["code"] == expected
    assert "private value" not in response.model_dump_json()
    assert execute.await_count == (0 if missing_request else 1)


async def test_booking_rejects_misplaced_fields_and_malformed_json(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from unittest.mock import AsyncMock

    monkeypatch.setattr(auth, "authenticate", lambda _: (uuid4(), "test"))
    execute = AsyncMock()
    monkeypatch.setattr(api.scheduling, "execute", execute)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=api.app),
        base_url="http://testserver/api/v1/",
        headers={"Idempotency-Key": str(uuid4()), "Content-Type": "application/json"},
    ) as client:
        body = {
            "title": "Schedule review",
            "start_at": "2040-01-02T12:00:00Z",
            "end_at": "2040-01-02T12:30:00Z",
            "timezone": "UTC",
        }
        bad_query = await client.post("appointments?member_ids=private", json=body)
        bad_json = await client.post("appointments", content=b'{"title": "private"')
        for result in (bad_query, bad_json):
            assert result.status_code == 422
            assert "private" not in result.text
        execute.assert_not_awaited()


def test_mcp_output_rejects_an_inconsistent_roster_even_when_json_shape_matches():
    # A structurally valid member list can still contradict the scheduling contract.
    roster = {"members": [{"id": str(uuid4()), "name": "Alice", "role": "required"}]}
    result = schemas.Result(ok=True, data=roster)
    with pytest.raises(ValueError, match="^Unexpected tool response$"):
        mcp_server._response("list_meeting_members", result)


@pytest.mark.parametrize(
    "result",
    [
        schemas.Result(ok=False),
        schemas.Result(
            ok=True, data={"available": True}, error=schemas.Error(code="invalid", message="bad")
        ),
        schemas.Result(
            ok=False, data={"available": True}, error=schemas.Error(code="invalid", message="bad")
        ),
        schemas.Result(ok=True, data={"available": "true"}),
    ],
)
def test_mcp_output_rejects_inconsistent_envelopes_and_wrong_boolean_type(result):
    with pytest.raises(ValueError, match="^Unexpected tool response$"):
        mcp_server._response("check_availability", result)


def test_mcp_typed_output_matches_both_serializations_and_discovery():
    import json

    result = schemas.Result(
        ok=True, data={"members": [{"name": "Alice", "role": "organizer", "id": str(uuid4())}]}
    )
    response = mcp_server._response("list_meeting_members", result)
    assert response.structuredContent == json.loads(response.content[0].text)
    Draft202012Validator(mcp_server._OUTPUT_SCHEMAS["list_meeting_members"]).validate(
        response.structuredContent
    )
