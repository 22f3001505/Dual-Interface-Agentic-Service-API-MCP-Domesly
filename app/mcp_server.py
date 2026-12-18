"""Official MCP Streamable HTTP transport for the shared scheduling service."""

import logging
import os
from typing import Any

from mcp import types
from mcp.server.lowlevel import Server
from mcp.server.streamable_http_manager import StreamableHTTPSessionManager
from mcp.server.transport_security import TransportSecuritySettings
from starlette.requests import Request
from starlette.routing import Route

from app import scheduling, schemas
from app.web import make_app

# SDK warnings may interpolate untrusted tool names and Origin values.
logging.getLogger("mcp.server").setLevel(logging.ERROR)
logger = logging.getLogger(__name__)
server = Server[dict[str, Any], Request](
    "Domesly",
    version="1.2.0",
    instructions=(
        "Use timezone-aware ISO timestamps and an IANA timezone. For mutations, send a fresh "
        "operation_id UUID. Reuse that ID only for an identical retry. The authenticated caller "
        "is the organizer for new meetings. Only organizers can change existing meetings."
    ),
)
_DESCRIPTIONS = {
    "find_users": "Look up registered members by name. Clarify ambiguous matches before inviting.",
    "check_availability": "Check a time for the caller and all specified members without reserving.",
    "book_appointment": "Reserve a 5-minute to 8-hour meeting. Omit the caller from member_ids.",
    "list_appointments": "List the caller's appointments, optionally filtering by time and status.",
    "get_appointment": "Retrieve a visible appointment including members, status and version.",
    "reschedule_appointment": "Move a scheduled appointment and all its members to a new slot.",
    "cancel_appointment": "Cancel a scheduled appointment and release its time for all participants.",
    "list_meeting_members": "List the meeting organizer, required members and optional members.",
    "add_meeting_member": "Add one registered user to a scheduled appointment and reserve their time.",
    "update_meeting_member": "Change one guest's role to required or optional.",
    "remove_meeting_member": "Remove one guest from the meeting and release their reservation.",
    "appointment_history": "Retrieve up to 100 recent changes for a visible appointment.",
    "get_operation_status": "Look up your committed mutation by operation_id after a lost response.",
}


def _output_schema(name: str) -> dict[str, Any]:
    """Describe both the typed success payload and the common failure envelope."""
    envelope = schemas.Result.model_json_schema(mode="serialization")
    payload = schemas.OUTPUTS[name].model_json_schema(mode="serialization")
    envelope["$defs"].update(payload.pop("$defs", {}))
    envelope["required"] = ["ok", "data", "error"]
    envelope["if"] = {"properties": {"ok": {"const": True}}}
    envelope["then"] = {"properties": {"data": payload, "error": {"type": "null"}}}
    envelope["else"] = {"properties": {"data": {"maxProperties": 0}, "error": {"type": "object"}}}
    return envelope


@server.list_tools()
async def list_tools() -> list[types.Tool]:
    return [
        types.Tool(
            name=name,
            description=_DESCRIPTIONS[name],
            inputSchema=model.model_json_schema(),
            outputSchema=_output_schema(name),
            annotations=types.ToolAnnotations(
                readOnlyHint=name not in schemas.MUTATIONS,
                destructiveHint=name
                in {
                    "cancel_appointment",
                    "remove_meeting_member",
                    "reschedule_appointment",
                    "update_meeting_member",
                },
                idempotentHint=True,
                openWorldHint=False,
            ),
        )
        for name, model in schemas.INPUTS.items()
    ]


def _failure(error: schemas.Error) -> types.CallToolResult:
    result = schemas.Result(ok=False, error=error)
    return types.CallToolResult(
        isError=True,
        structuredContent=result.model_dump(mode="json"),
        content=[types.TextContent(type="text", text=result.model_dump_json())],
    )


# Use the service's Pydantic input validation. The SDK's default validation errors
# echo rejected values and skip the service's audit event.
@server.call_tool(validate_input=False)
async def call_tool(name: str, arguments: dict[str, Any]) -> dict[str, Any] | types.CallToolResult:
    try:
        request = server.request_context.request
        if request is None:
            return _failure(schemas.Error(code="unauthorized", message="Authentication required."))
        state = request.state
        result = await scheduling.execute(
            name,
            arguments,
            actor_id=state.actor_id,
            request_id=state.request_id,
            correlation_id=state.correlation_id,
            conversation_id=state.conversation_id,
            source="mcp",
        )
        if result.ok:
            # A dict lets the SDK check outputSchema and supply text for older clients.
            return result.model_dump(mode="json")
        assert result.error is not None
        return _failure(result.error)
    except Exception as exc:
        # The SDK would otherwise return the exception text (possibly SQL) to the client.
        logger.error("Scheduling tool failed (%s)", type(exc).__name__)
        return _failure(schemas.Error(code="unavailable", message="Unable to verify the outcome."))


_published_port = int(os.getenv("MCP_PORT", "8001"))
transport = StreamableHTTPSessionManager(
    app=server,
    stateless=True,
    json_response=True,
    security_settings=TransportSecuritySettings(
        allowed_hosts=["mcp:*", "localhost:*", "127.0.0.1:*", "testserver"],
        allowed_origins=[f"http://{host}:{_published_port}" for host in ("127.0.0.1", "localhost")],
    ),
)
app = make_app("mcp", transport=transport)
app.router.routes.append(Route("/mcp", endpoint=transport.asgi_app, name="mcp"))
