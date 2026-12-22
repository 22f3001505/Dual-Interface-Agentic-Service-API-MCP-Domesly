"""Official MCP Streamable HTTP transport for the shared scheduling service."""

import logging
import os
from typing import Any

from mcp import types
from mcp.server.lowlevel import Server
from mcp.server.streamable_http_manager import StreamableHTTPSessionManager
from mcp.server.transport_security import TransportSecuritySettings
from pydantic import ValidationError
from starlette.requests import Request
from starlette.routing import Route

from app import PROJECT_TITLE, __version__, audit_queue, scheduling, schemas
from app.web import make_app

# SDK warnings may interpolate untrusted tool names and Origin values.
logging.getLogger("mcp.server").setLevel(logging.ERROR)
logger = logging.getLogger(__name__)
server = Server[dict[str, Any], Request](
    PROJECT_TITLE,
    version=__version__,
    instructions=(
        "Use timezone-aware ISO timestamps and an IANA timezone. For mutations, send a fresh "
        "operation_id UUID. Reuse that ID only for an identical retry. The authenticated caller "
        "is the organizer for new meetings. Only organizers can change existing meetings."
    ),
)
_DESCRIPTIONS = {
    "get_workspace": "Read the signed-in profile and up to 25 users, including the caller.",
    "find_users": "Look up registered members by name. Clarify ambiguous matches before inviting.",
    "check_availability": "Check a time for the caller and all specified members without reserving.",
    "book_appointment": "Reserve a 5-minute to 8-hour meeting. Omit the caller from member_ids.",
    "list_appointments": (
        "List the caller's appointments by time and status. "
        "For the next page pass next_cursor as cursor with the same filters."
    ),
    "get_appointment": "Retrieve a visible appointment including members, status and version.",
    "reschedule_appointment": "Move a scheduled appointment and all its members to a new slot.",
    "cancel_appointment": "Cancel a scheduled appointment and release its time for all participants.",
    "list_meeting_members": "List the meeting organizer, required members and optional members.",
    "add_meeting_member": "Add one registered user to a scheduled appointment and reserve their time.",
    "update_meeting_member": "Change one guest's role to required or optional.",
    "remove_meeting_member": "Remove one guest from the meeting and release their reservation.",
    "appointment_history": "List changes newest first. Pass next_before_version as before_version for older changes.",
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


# These descriptions depend only on the release, never on a caller or session.
# Generate them once before the event loop starts serving discovery requests.
_OUTPUT_SCHEMAS = {name: _output_schema(name) for name in schemas.INPUTS}
_TOOLS = tuple(
    types.Tool(
        name=name,
        description=_DESCRIPTIONS[name],
        inputSchema=model.model_json_schema(),
        outputSchema=_OUTPUT_SCHEMAS[name],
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
)


async def list_tools() -> list[types.Tool]:
    # Isolate mutable nested schemas from callers and the SDK's own cache.
    return [tool.model_copy(deep=True) for tool in _TOOLS]


def _response(name: str, result: schemas.Result) -> types.CallToolResult:
    # CallToolResult bypasses SDK output checks. Use the same compiled models
    # that publish discovery schemas, including cross-field scheduling checks.
    if result.ok:
        model = schemas.OUTPUTS.get(name)
        if model is None or result.error is not None:
            raise ValueError("Unexpected tool response")
        try:
            payload = model.model_validate(result.data)
            # Re-serialize the validated object so both representations have
            # canonical timestamps, identifiers and field types.
            result = schemas.Result(ok=True, data=payload.model_dump(mode="json"))
        except ValidationError:
            raise ValueError("Unexpected tool response") from None
    elif result.error is None or result.data:
        raise ValueError("Unexpected tool response")
    data = result.model_dump(mode="json")
    return types.CallToolResult(
        isError=not result.ok,
        structuredContent=data,
        content=[types.TextContent(type="text", text=result.model_dump_json())],
    )


def _failure(code: str, message: str) -> types.CallToolResult:
    return _response("", schemas.Result(ok=False, error=schemas.Error(code=code, message=message)))


async def call_tool(name: str, arguments: dict[str, Any]) -> types.CallToolResult:
    try:
        request = server.request_context.request
        if request is None:
            return _failure("unauthorized", "Authentication required.")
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
        return _response(name, result)
    except Exception as exc:
        # The SDK would otherwise return the exception text (possibly SQL) to the client.
        logger.error("Scheduling tool failed (%s)", type(exc).__name__)
        return _failure("unavailable", "Unable to verify the outcome.")


# The SDK's untyped registration decorators need not erase our handler types.
# The service validates inputs so rejected arguments are sanitized and audited.
server.list_tools()(list_tools)  # type: ignore[no-untyped-call]
server.call_tool(validate_input=False)(call_tool)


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
app = make_app("mcp", transport=transport, maintenance=audit_queue.maintain)
app.router.routes.append(Route("/mcp", endpoint=transport.asgi_app, name="mcp"))
