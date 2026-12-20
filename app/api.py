"""Versioned HTTP adapter for the shared scheduling service."""

import re
from typing import Annotated, Any
from uuid import UUID

from fastapi import Header, Query, Request
from fastapi.responses import JSONResponse
from pydantic import Field, field_validator

from app import scheduling, schemas
from app.web import make_app, router

app = make_app("api")
api = router()

OperationID = Annotated[
    UUID,
    Header(alias="Idempotency-Key", description="Reuse this UUID only to retry the same mutation."),
]
type Response = dict[str, Any] | JSONResponse


class ChangeOptions(schemas.Schema):
    expected_version: int | None = Field(
        default=None,
        ge=1,
        le=2**31 - 1,
        strict=True,
        description="Require this appointment version.",
    )

    @field_validator("expected_version", mode="before")
    @classmethod
    def decimal_version(cls, value: object) -> object:
        if isinstance(value, str) and re.fullmatch(r"[0-9]{1,10}", value):
            return int(value)
        return value


Version = Annotated[ChangeOptions, Query()]


class CalendarFilters(schemas.ListAppointments):
    @field_validator("limit", "offset", mode="before")
    @classmethod
    def parse_integer(cls, value: object) -> object:
        # HTTP query values arrive as strings. Keep the service and MCP types strict.
        if isinstance(value, str) and len(value) <= 5 and value.isascii() and value.isdecimal():
            return int(value)
        return value


async def _dispatch(request: Request, tool: str, **arguments: Any) -> Response:
    if tool in {"cancel_appointment", "remove_meeting_member"}:
        # These routes have no request model. Preserve empty-object clients, but
        # never silently ignore a misplaced expected_version or operation ID.
        if not re.fullmatch(rb"\s*(?:\{\s*\})?\s*", await request.body()):
            return JSONResponse(
                {"error": {"code": "validation", "message": "This operation takes no body."}},
                status_code=422,
            )
    if tool in {"book_appointment", "check_availability"} and request.query_params:
        return JSONResponse(
            {"error": {"code": "validation", "message": "Unexpected query parameters."}},
            status_code=422,
        )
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
    options: Version,
) -> Response:
    """Move a meeting and all its participants to a new slot."""
    return await _dispatch(
        request,
        "reschedule_appointment",
        appointment_id=appointment_id,
        operation_id=operation_id,
        expected_version=options.expected_version,
        **body.model_dump(),
    )


@api.post("/appointments/{appointment_id}/cancel", response_model=schemas.Appointment)
async def cancel_appointment(
    request: Request,
    appointment_id: UUID,
    operation_id: OperationID,
    options: Version,
) -> Response:
    """Cancel a scheduled appointment and release its reservations."""
    return await _dispatch(
        request,
        "cancel_appointment",
        appointment_id=appointment_id,
        operation_id=operation_id,
        expected_version=options.expected_version,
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
    options: Version,
) -> Response:
    return await _dispatch(
        request,
        "add_meeting_member",
        appointment_id=appointment_id,
        operation_id=operation_id,
        expected_version=options.expected_version,
        **body.model_dump(),
    )


@api.patch("/appointments/{appointment_id}/members/{user_id}", response_model=schemas.Appointment)
async def update_meeting_member(
    request: Request,
    appointment_id: UUID,
    user_id: UUID,
    operation_id: OperationID,
    body: schemas.UpdateMemberBody,
    options: Version,
) -> Response:
    """Change the member's attendance role."""
    return await _dispatch(
        request,
        "update_meeting_member",
        appointment_id=appointment_id,
        user_id=user_id,
        operation_id=operation_id,
        expected_version=options.expected_version,
        **body.model_dump(),
    )


@api.delete("/appointments/{appointment_id}/members/{user_id}", response_model=schemas.Appointment)
async def remove_meeting_member(
    request: Request,
    appointment_id: UUID,
    user_id: UUID,
    operation_id: OperationID,
    options: Version,
) -> Response:
    """Remove the member, release their slot and return the updated meeting."""
    return await _dispatch(
        request,
        "remove_meeting_member",
        appointment_id=appointment_id,
        user_id=user_id,
        operation_id=operation_id,
        expected_version=options.expected_version,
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
