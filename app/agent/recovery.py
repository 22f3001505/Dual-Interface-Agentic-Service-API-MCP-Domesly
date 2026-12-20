"""Reconcile a crashed agent's private checkpoint using only the MCP read interface."""

from time import monotonic
from uuid import UUID, uuid5

from app.agent.client import RemoteTools, ToolUnavailable
from app.agent.contracts import Rejected, verified
from app.agent.memory import Recovery, unknown_reply
from app.agent.replies import ERRORS, render
from app.agent.turn import Action


async def reconcile(recovery: Recovery, token: str, correlation_id: UUID) -> None:
    lease, change = recovery.lease, recovery.change
    start = monotonic()
    error = "LeaseExpired"
    if result := recovery.local_reply():
        await lease.finish(
            *result, error=None if lease.write_possible else error, duration_ms=0, recovered=True
        )
        return
    if change:
        key = {"operation_id": str(uuid5(lease.id, "mutation"))}
        query = Action("get_operation_status", key)
        mutation = Action(change.name, {**change.arguments, **key})
        try:
            async with (
                lease.keep_alive(10),
                RemoteTools(token, correlation_id, lease.conversation_id) as tools,
            ):
                operation = verified(query, await tools.call(query), lease.actor)
            if operation["tool"] != change.name:
                raise ToolUnavailable
            snapshot = verified(mutation, {"ok": True, "data": operation["result"]}, lease.actor)
        except (Rejected, ToolUnavailable, TimeoutError) as exc:
            error = exc.code if isinstance(exc, Rejected) else type(exc).__name__
        else:
            await lease.finish(
                render(mutation, snapshot),
                {
                    "last_appointment_id": snapshot["id"],
                    "last_appointment_version": snapshot["version"],
                },
                duration_ms=round(1000 * (monotonic() - start)),
                recovered=True,
            )
            return
    # The key survived retention, but its snapshot cannot verify the original
    # target or result. Another status check would produce the same response.
    reply = ERRORS[error] if error == "operation_expired" else unknown_reply(lease.id)
    await lease.finish(
        reply,
        {},
        "unknown",
        error=error,
        duration_ms=round(1000 * (monotonic() - start)),
        recovered=True,
    )
