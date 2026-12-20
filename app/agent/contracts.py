"""Validation shared by normal MCP calls and post-crash reconciliation."""

from datetime import datetime
from uuid import UUID
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from jsonschema import Draft202012Validator
from mcp.types import Tool
from pydantic import ValidationError
from referencing import Registry

from app.agent.calendar_pages import PAGE_SIZE, cap_calendar_page
from app.agent.client import ToolUnavailable
from app.agent.providers import Action, Data
from app.agent.replies import ERRORS
from app.schemas import INPUTS, MUTATIONS, OUTPUTS, Result


class Rejected(Exception):
    def __init__(self, code: str):
        self.code = code if code in ERRORS else "invalid"


def validate(action: Action, tools: dict[str, Tool]) -> Action:
    action = cap_calendar_page(action)
    if action.name not in tools:
        raise Rejected("invalid")
    # Never resolve remote schema references. The local contract also applies.
    schema = tools[action.name].inputSchema
    if not Draft202012Validator(schema, registry=Registry()).is_valid(action.arguments):
        raise Rejected("validation")
    try:
        validated = INPUTS[action.name].model_validate(action.arguments)
    except ValidationError as exc:
        raise Rejected("validation") from exc
    return Action(action.name, validated.model_dump(mode="json", exclude_unset=True))


def _matches_change(action: Action, data: Data, actor: UUID | None) -> bool:
    """Check the committed snapshot against the requested transition."""
    args = action.arguments
    status = "cancelled" if action.name == "cancel_appointment" else "scheduled"
    members: dict[str, str] = {m["id"]: m["role"] for m in data["members"]}
    if data["organizer_id"] != str(actor) or members.get(str(actor)) != "organizer":
        return False
    if data["status"] != status:
        return False
    if "expected_version" in args and data["version"] != args["expected_version"] + 1:
        return False
    if "start_at" in args:
        if data["timezone"] != args["timezone"]:
            return False
        for key in ("start_at", "end_at"):
            if datetime.fromisoformat(data[key]) != datetime.fromisoformat(args[key]):
                return False
    if action.name == "book_appointment":
        expected = dict.fromkeys(args.get("member_ids", []), "required")
        expected[str(actor)] = "organizer"
        return data["title"] == args["title"].strip() and members == expected
    if action.name == "remove_meeting_member":
        return args["user_id"] not in members
    if "user_id" in args:
        role: str = args.get("role", "required")
        return members.get(args["user_id"]) == role
    return True


def verified(action: Action, raw: Data, actor: UUID | None) -> Data:
    try:
        result = Result.model_validate(raw, strict=True)
        if not result.ok:
            if not result.error or result.error.code == "unavailable":
                raise ToolUnavailable
            raise Rejected(result.error.code)
        if result.error:
            raise ToolUnavailable
        data = OUTPUTS[action.name].model_validate(result.data).model_dump(mode="json")
        if action.name == "list_appointments" and len(data["appointments"]) > action.arguments.get(
            "limit", PAGE_SIZE
        ):
            raise ToolUnavailable
        if "id" in data:
            ZoneInfo(data["timezone"])
            if data["id"] != action.arguments.get("appointment_id", data["id"]):
                raise ToolUnavailable
            if action.name in MUTATIONS and not _matches_change(action, data, actor):
                raise ToolUnavailable
        return data
    except (ValidationError, ZoneInfoNotFoundError, ValueError) as exc:
        raise ToolUnavailable from exc
