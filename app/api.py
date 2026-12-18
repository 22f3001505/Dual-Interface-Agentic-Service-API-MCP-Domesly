"""Versioned HTTP adapter for the shared scheduling service."""

from typing import Annotated, Any
from uuid import UUID

from fastapi import Header, Query, Request
from fastapi.responses import JSONResponse
from pydantic import field_validator

from app import scheduling, schemas
from app.web import make_app, router

app = make_app("api")
api = router()

OperationID = Annotated[
    UUID,
    Header(alias="Idempotency-Key", description="Reuse this UUID only to retry the same mutation."),
]
Version = Annotated[int | None, Query(ge=1, description="Require this appointment version.")]
type Response = dict[str, Any] | JSONResponse


class CalendarFilters(schemas.ListAppointments):
    @field_validator("limit", "offset", mode="before")
    @classmethod
    def parse_integer(cls, value: object) -> object:
        # HTTP query values arrive as strings. Keep the service and MCP types strict.
        if isinstance(value, str) and len(value) <= 5 and value.isascii() and value.isdecimal():
            return int(value)
        return value


async def _dispatch(request: Request, tool: str, **arguments: Any) -> Response:
    state = request.state
    result = await scheduling.execute(
        tool,
        arguments,
        actor_id=state.actor_id,
        request_id=state.request_id,
        correlation_id=state.correlation_id,
        conversation_id=state.conversation_id,
        source="api",
    )
    if not result.ok:
        return JSONResponse(result.model_dump(mode="json", include={"error"}), result.status_code)
    return result.data


@api.post("/appointments", status_code=201, response_model=schemas.Appointment)
async def book_appointment(
    request: Request, operation_id: OperationID, body: schemas.BookBody
) -> Response:
    """Reserve a time slot for the caller and the specified members."""
    return await _dispatch(
        request, "book_appointment", operation_id=operation_id, **body.model_dump()
    )


@api.get("/appointments", response_model=schemas.Appointments)
async def list_appointments(
    request: Request, filters: Annotated[CalendarFilters, Query()]
) -> Response:
    """List appointments in the caller's calendar."""
    return await _dispatch(request, "list_appointments", **filters.model_dump())


@api.get("/appointments/{appointment_id}", response_model=schemas.Appointment)
async def get_appointment(request: Request, appointment_id: UUID) -> Response:
    return await _dispatch(request, "get_appointment", appointment_id=appointment_id)


@api.patch("/appointments/{appointment_id}/reschedule", response_model=schemas.Appointment)
async def reschedule_appointment(
    request: Request,
    appointment_id: UUID,
    operation_id: OperationID,
    body: schemas.TimeWindow,
    expected_version: Version = None,
) -> Response:
    """Move a meeting and all its participants to a new slot."""
    return await _dispatch(
        request,
        "reschedule_appointment",
        appointment_id=appointment_id,
        operation_id=operation_id,
        expected_version=expected_version,
        **body.model_dump(),
    )


@api.post("/appointments/{appointment_id}/cancel", response_model=schemas.Appointment)
async def cancel_appointment(
    request: Request,
    appointment_id: UUID,
    operation_id: OperationID,
    expected_version: Version = None,
) -> Response:
    """Cancel a scheduled appointment and release its reservations."""
    return await _dispatch(
        request,
        "cancel_appointment",
        appointment_id=appointment_id,
        operation_id=operation_id,
        expected_version=expected_version,
    )


@api.get("/appointments/{appointment_id}/members", response_model=schemas.Members)
async def list_meeting_members(request: Request, appointment_id: UUID) -> Response:
    return await _dispatch(request, "list_meeting_members", appointment_id=appointment_id)


@api.post("/appointments/{appointment_id}/members", response_model=schemas.Appointment)
async def add_meeting_member(
    request: Request,
    appointment_id: UUID,
    operation_id: OperationID,
    body: schemas.AddMemberBody,
    expected_version: Version = None,
) -> Response:
    return await _dispatch(
        request,
        "add_meeting_member",
        appointment_id=appointment_id,
        operation_id=operation_id,
        expected_version=expected_version,
        **body.model_dump(),
    )


@api.patch("/appointments/{appointment_id}/members/{user_id}", response_model=schemas.Appointment)
async def update_meeting_member(
    request: Request,
    appointment_id: UUID,
    user_id: UUID,
    operation_id: OperationID,
    body: schemas.UpdateMemberBody,
    expected_version: Version = None,
) -> Response:
    """Change the member's attendance role."""
    return await _dispatch(
        request,
        "update_meeting_member",
        appointment_id=appointment_id,
        user_id=user_id,
        operation_id=operation_id,
        expected_version=expected_version,
        **body.model_dump(),
    )


@api.delete("/appointments/{appointment_id}/members/{user_id}", response_model=schemas.Appointment)
async def remove_meeting_member(
    request: Request,
    appointment_id: UUID,
    user_id: UUID,
    operation_id: OperationID,
    expected_version: Version = None,
) -> Response:
    """Remove the member, release their slot and return the updated meeting."""
    return await _dispatch(
        request,
        "remove_meeting_member",
        appointment_id=appointment_id,
        user_id=user_id,
        operation_id=operation_id,
        expected_version=expected_version,
    )


@api.post("/availability/check", response_model=schemas.Available)
async def check_availability(request: Request, body: schemas.Availability) -> Response:
    """Check shared availability without making a reservation."""
    return await _dispatch(request, "check_availability", **body.model_dump())


@api.get("/users", response_model=schemas.Users)
async def find_users(request: Request, filters: Annotated[schemas.FindUsers, Query()]) -> Response:
    """Look up member IDs in the directory."""
    return await _dispatch(request, "find_users", **filters.model_dump())


@api.get("/operations/{operation_id}", response_model=schemas.Operation)
async def get_operation_status(request: Request, operation_id: UUID) -> Response:
    """Look up the caller's committed mutation by its idempotency key."""
    return await _dispatch(request, "get_operation_status", operation_id=operation_id)


@api.get("/appointments/{appointment_id}/history", response_model=schemas.Events)
async def appointment_history(request: Request, appointment_id: UUID) -> Response:
    return await _dispatch(request, "appointment_history", appointment_id=appointment_id)


app.include_router(api)
