"""Versioned scheduling references at the boundary of private JSONB memory."""

from datetime import date
from typing import Any, Literal, Self
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, model_validator

from app.agent.calendar_pages import CalendarPage
from app.schemas import INPUTS, MUTATIONS


class Stored(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)


class Change(Stored):
    name: str
    arguments: dict[str, Any]

    @model_validator(mode="after")
    def validate_change(self) -> Self:
        if self.name not in MUTATIONS or "operation_id" in self.arguments:
            raise ValueError("Expected a scheduling change without a replay key")
        args = INPUTS[self.name].model_validate({**self.arguments, "operation_id": UUID(int=0)})
        if self.name != "book_appointment" and not getattr(args, "expected_version", None):
            raise ValueError("An existing meeting requires a version")
        self.arguments = args.model_dump(mode="json", exclude={"operation_id"}, exclude_unset=True)
        return self


class Proposal(Change):
    proposal_id: UUID
    expires: float


class MoveDraft(Stored):
    id: UUID
    version: int = Field(ge=1, strict=True)
    day: date
    explicit_day: bool | None = None  # Absent in drafts saved before 1.4.1.
    hour: str | None
    minute: str | None = Field(default=None, pattern=r"^[0-5][0-9]$")
    expires: float


class MemberDraft(Stored):
    id: UUID
    verb: Literal["add", "invite", "remove", "make", "update"]
    role: Literal["optional", "required"] | None
    expires: float


class ConversationState(Stored):
    last_appointment_id: UUID | None = None
    last_appointment_version: int | None = Field(default=None, ge=1, strict=True)
    pending_action: Proposal | None = None
    clarification: str | None = None
    booking_draft: str | None = Field(default=None, max_length=8192)
    availability_draft: str | None = Field(default=None, max_length=8192)
    schedule_expires: float | None = None
    move_draft: MoveDraft | None = None
    member_draft: MemberDraft | None = None
    calendar_page: CalendarPage | None = None

    @model_validator(mode="after")
    def single_draft(self) -> Self:
        if self.last_appointment_version is not None and self.last_appointment_id is None:
            raise ValueError("A version requires a selected appointment")
        if self.schedule_expires is not None and not (
            self.booking_draft or self.availability_draft
        ):
            raise ValueError("A scheduling deadline requires a draft")
        choices = (
            self.pending_action,
            self.move_draft,
            self.member_draft,
            self.calendar_page,
            self.booking_draft,
            self.availability_draft,
        )
        if sum(item is not None for item in choices) > 1:
            raise ValueError("Conflicting pending requests")
        return self

    def as_data(self) -> dict[str, Any]:
        # Preserve null hour within a date-only move draft.
        return self.model_dump(mode="json", exclude_unset=True)
