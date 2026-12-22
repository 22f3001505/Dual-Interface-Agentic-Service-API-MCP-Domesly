"""Contracts shared by the REST routes, the MCP tool registry and the scheduler."""

from base64 import urlsafe_b64decode, urlsafe_b64encode
from datetime import UTC, datetime, timedelta
from struct import Struct
from typing import Annotated, Any, Literal, Self
from uuid import UUID
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError, available_timezones

from pydantic import (
    AfterValidator,
    AwareDatetime,
    BaseModel,
    BeforeValidator,
    ConfigDict,
    Field,
    model_validator,
)

MAX_GUESTS = 20
DIRECTORY_LIMIT = 25
MAX_DURATION = timedelta(hours=8)
# Build once at startup. Reject non-IANA system files and avoid filesystem
# lookups for misspelled names on the async request path.
_TIMEZONES = frozenset(available_timezones())
Role = Literal["required", "optional"]
Status = Literal["scheduled", "cancelled"]


def _zone(value: str) -> str:
    if value not in _TIMEZONES:
        raise ValueError("Unknown IANA timezone")
    try:
        ZoneInfo(value)
    except (ZoneInfoNotFoundError, ValueError, OSError):
        raise ValueError("Unknown IANA timezone") from None
    return value


def _iso(value: object) -> str | datetime:
    if isinstance(value, datetime):
        return value
    if isinstance(value, str) and len(value) <= 40 and "T" in value:
        return value
    raise ValueError("Expected ISO 8601 date and time with a UTC offset")


def _representable(value: datetime) -> datetime:
    # Timezone conversion at Python's extreme year boundaries can overflow.
    if not 2 <= value.year <= 9998:
        raise ValueError("Date outside supported range")
    return value


Instant = Annotated[AwareDatetime, BeforeValidator(_iso), AfterValidator(_representable)]
Timezone = Annotated[str, Field(min_length=1, max_length=64), AfterValidator(_zone)]
Line = Annotated[str, Field(min_length=1, pattern=r"^[^\x00-\x1f\x7f]+$")]


class Schema(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class TimeWindow(Schema):
    start_at: Instant
    end_at: Instant
    timezone: Timezone

    @model_validator(mode="after")
    def valid_window(self) -> Self:
        zone = ZoneInfo(self.timezone)
        start, end = self.start_at.astimezone(UTC), self.end_at.astimezone(UTC)
        # A same-zone conversion can leave a nonexistent local wall time unchanged.
        # Round-trip via UTC and check the local representation returned to clients.
        for instant, utc in ((self.start_at, start), (self.end_at, end)):
            local = _representable(utc.astimezone(zone))
            if instant.utcoffset() != local.utcoffset() and (
                instant.tzinfo == zone or instant.utcoffset() != timedelta(0)
            ):
                raise ValueError("Use UTC or an offset valid in the specified timezone")
        duration = end - start
        if not timedelta(minutes=5) <= duration <= MAX_DURATION:
            raise ValueError("Duration must be between 5 minutes and 8 hours")
        return self


class Availability(TimeWindow):
    member_ids: list[UUID] = Field(default_factory=list, max_length=MAX_GUESTS)

    @model_validator(mode="after")
    def unique_members(self) -> Self:
        if len(set(self.member_ids)) != len(self.member_ids):
            raise ValueError("Duplicate member IDs")
        return self


class BookBody(Availability):
    title: Line = Field(max_length=160)


class GetOperation(Schema):
    operation_id: UUID


class GetAppointment(Schema):
    appointment_id: UUID


class ExistingMutation(GetAppointment, GetOperation):
    expected_version: int | None = Field(default=None, strict=True, ge=1, le=2**31 - 1)


class Book(BookBody, GetOperation):
    pass


class Cancel(ExistingMutation):
    pass


class Reschedule(TimeWindow, ExistingMutation):
    pass


class AddMemberBody(Schema):
    user_id: UUID
    role: Role = "required"


class UpdateMemberBody(Schema):
    role: Role


class AddMember(AddMemberBody, ExistingMutation):
    pass


class UpdateMember(UpdateMemberBody, ExistingMutation):
    user_id: UUID


class RemoveMember(ExistingMutation):
    user_id: UUID


class ListMembers(GetAppointment):
    pass


class HistoryPage(Schema):
    limit: int = Field(default=100, strict=True, ge=1, le=100)
    before_version: int | None = Field(
        default=None,
        strict=True,
        ge=1,
        le=2**31 - 1,
        description="Return only versions older than this exclusive boundary.",
    )


class History(GetAppointment, HistoryPage):
    pass


# 8 signed bytes for the UTC timestamp and 16 for the UUID give 32 unpadded
# base64url characters. The cursor is a position only, never an access grant.
_POSITION = Struct("!q16s")
_EPOCH = datetime(1970, 1, 1, tzinfo=UTC)
_MICROSECOND = timedelta(microseconds=1)
CalendarCursor = Annotated[str, Field(pattern=r"^v1\.[A-Za-z0-9_-]{32}$", max_length=35)]


def calendar_cursor(start_at: datetime, appointment_id: UUID) -> str:
    micros = (start_at.astimezone(UTC) - _EPOCH) // _MICROSECOND
    encoded = urlsafe_b64encode(_POSITION.pack(micros, appointment_id.bytes))
    return "v1." + encoded.decode("ascii")


class ListAppointments(Schema):
    start_at: Instant | None = None
    end_at: Instant | None = None
    status: Status | None = None
    limit: int = Field(default=25, ge=1, le=100, strict=True)
    offset: int = Field(default=0, ge=0, le=10_000, strict=True)
    cursor: CalendarCursor | None = Field(
        default=None, description="Pass next_cursor with the same filters and omit offset."
    )

    @property
    def position(self) -> tuple[datetime, UUID] | None:
        if self.cursor is None:
            return None
        micros, identity = _POSITION.unpack(urlsafe_b64decode(self.cursor[3:]))
        try:
            return _EPOCH + micros * _MICROSECOND, UUID(bytes=identity)
        except OverflowError:
            raise ValueError("Cursor timestamp outside supported range") from None

    @model_validator(mode="after")
    def valid_filter(self) -> Self:
        if self.position and self.offset:
            raise ValueError("Use either a cursor or a nonzero offset")
        # Python compares wall times when tzinfo objects match, ignoring fold.
        if (
            self.start_at
            and self.end_at
            and self.end_at.astimezone(UTC) <= self.start_at.astimezone(UTC)
        ):
            raise ValueError("End must follow start")
        return self


class GetWorkspace(Schema):
    """The caller's identity comes exclusively from the authenticated request."""


class FindUsers(Schema):
    query: Line = Field(max_length=80)


class User(Schema):
    id: UUID
    name: Line = Field(max_length=80)
    timezone: Timezone


class Users(Schema):
    users: list[User] = Field(max_length=DIRECTORY_LIMIT)


class Workspace(Users):
    me: User

    @model_validator(mode="after")
    def valid_directory(self) -> Self:
        if self.me not in self.users or len({user.id for user in self.users}) != len(self.users):
            raise ValueError("Workspace must include the caller and list each user once")
        return self


class Member(Schema):
    id: UUID
    name: Line = Field(max_length=80)
    role: Literal["organizer", "required", "optional"]


class Members(Schema):
    members: list[Member] = Field(min_length=1, max_length=MAX_GUESTS + 1)

    @model_validator(mode="after")
    def valid_members(self) -> Self:
        if len({member.id for member in self.members}) != len(self.members):
            raise ValueError("Duplicate member IDs")
        if sum(member.role == "organizer" for member in self.members) != 1:
            raise ValueError("Exactly one organizer required")
        return self


class Appointment(Members, TimeWindow):
    id: UUID
    organizer_id: UUID
    title: Line = Field(max_length=160)
    status: Status
    version: int = Field(strict=True, ge=1)

    @model_validator(mode="after")
    def valid_owner(self) -> Self:
        if not any(m.id == self.organizer_id and m.role == "organizer" for m in self.members):
            raise ValueError("Organizer ID and membership must agree")
        return self


class Appointments(Schema):
    appointments: list[Appointment] = Field(max_length=100)
    next_cursor: CalendarCursor | None = None


class Available(Schema):
    available: bool = Field(strict=True)


class Operation(Schema):
    status: Literal["committed"]
    tool: str
    result: Appointment


class Event(Schema):
    tool: str
    actor_id: UUID
    created_at: AwareDatetime
    version: int
    changes: dict[str, Any]


class Events(Schema):
    events: list[Event] = Field(max_length=100)
    next_before_version: int | None = Field(default=None, strict=True, ge=1, le=2**31 - 1)


class Error(Schema):
    code: str
    message: str


class Result(Schema):
    ok: bool
    data: dict[str, Any] = Field(default_factory=dict)
    error: Error | None = None
    status_code: int = Field(default=200, exclude=True)


INPUTS: dict[str, type[BaseModel]] = {
    "book_appointment": Book,
    "cancel_appointment": Cancel,
    "reschedule_appointment": Reschedule,
    "add_meeting_member": AddMember,
    "update_meeting_member": UpdateMember,
    "remove_meeting_member": RemoveMember,
    "get_appointment": GetAppointment,
    "list_appointments": ListAppointments,
    "list_meeting_members": ListMembers,
    "check_availability": Availability,
    "get_workspace": GetWorkspace,
    "find_users": FindUsers,
    "get_operation_status": GetOperation,
    "appointment_history": History,
}

OUTPUTS: dict[str, type[BaseModel]] = {
    "book_appointment": Appointment,
    "cancel_appointment": Appointment,
    "reschedule_appointment": Appointment,
    "add_meeting_member": Appointment,
    "update_meeting_member": Appointment,
    "remove_meeting_member": Appointment,
    "get_appointment": Appointment,
    "list_appointments": Appointments,
    "list_meeting_members": Members,
    "check_availability": Available,
    "get_workspace": Workspace,
    "find_users": Users,
    "get_operation_status": Operation,
    "appointment_history": Events,
}

MUTATIONS = frozenset(
    name for name, schema in INPUTS.items() if issubclass(schema, (Book, ExistingMutation))
)
