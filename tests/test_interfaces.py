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
