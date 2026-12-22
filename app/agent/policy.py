"""Bind a discovered tool to the user's verified references, guests and time."""

import re
from collections.abc import Awaitable, Callable
from uuid import uuid5

from mcp.types import Tool

from app.agent.contracts import Rejected, validate
from app.agent.focus import clear_focus
from app.agent.intent import (
    MEETING_ID,
    SlotRequest,
    availability_question,
    calendar_request,
    cancel_request,
    clarify,
    grounded_users,
    inspection_request,
    matches_member_request,
    quoted_title,
    read_request,
    roster_request,
)
from app.agent.turn import MAX_NAMED_GUESTS, Action, Data, Turn, name_key
from app.schemas import INPUTS, MUTATIONS


def _target(turn: Turn) -> str | None:
    # An explicit selection supersedes focus. Do not let the model choose
    # among multiple supplied IDs, or fall back to stale context.
    explicit = set(re.findall(rf"\b{MEETING_ID}\b", turn.message.lower()))
    if explicit:
        return next(iter(explicit)) if len(explicit) == 1 else None
    focus = turn.state.get("last_appointment_id")
    return focus if isinstance(focus, str) else None


def planner_tools(turn: Turn, tools: dict[str, Tool]) -> dict[str, Tool]:
    """Only describe actions usable at this step. Recompute after each observation."""
    if roster_request(turn):
        choices = {"get_appointment", "list_meeting_members"}
    elif lookup := inspection_request(turn):
        choices = {lookup.name}
    elif calendar_request(turn):
        choices = {"list_appointments"}
    elif availability_question(turn):
        choices = {"check_availability", "find_users"}
    elif cancel_request(turn):
        choices = {"get_appointment", "cancel_appointment"}
    else:
        choices = set(tools)
        if _target(turn) is None:
            # The planner must search before inspecting a specific appointment.
            choices = {k for k in choices if "appointment_id" not in INPUTS[k].model_fields}
        if read_request(turn.message):
            # A unique search result can unlock detail reads, never edits.
            choices.difference_update(MUTATIONS)
    return {name: tool for name, tool in tools.items() if name in choices}


def _constrain(
    tools: dict[str, Tool],
    confirm_writes: bool,
    turn: Turn,
    slot: SlotRequest | None,
    action: Action,
) -> Action:
    """Bind a validated tool choice to the user's explicit names and scheduling window."""
    args = action.arguments
    if action.name in MUTATIONS:
        if not matches_member_request(turn, action) or calendar_request(turn):
            return clarify("intent")
        if slot:
            if slot.title is None or action.name != "book_appointment":
                return clarify("intent")
            if isinstance(slot.window, Action):
                return slot.window if grounded_users(turn, slot) else clarify("member")
            if not slot.matches(args):
                return clarify("date_time")
        if action.name == "book_appointment":
            # Bind the title even after a lookup or an availability check.
            title = slot.title if slot else quoted_title(turn.message)
            if title is not None and args["title"] != title:
                action = validate(Action(action.name, {**args, "title": title}), tools)
                args = action.arguments
    if "user_id" in args:
        if not grounded_users(turn, slot) or turn.resolved_users().keys() != {args["user_id"]}:
            return clarify("member")
    if action.name not in {"book_appointment", "check_availability"}:
        return action
    clear_focus(turn.state)
    if slot and isinstance(slot.window, Action):
        return slot.window
    if not grounded_users(turn, slot):
        return clarify("member")

    # The organizer is implicit for both booking and availability.
    actor = str(turn.actor_id)
    if confirm_writes and actor in args.get("member_ids", []):
        args["member_ids"].remove(actor)
    resolved = turn.resolved_users().keys() - {actor}
    requested = set(args.get("member_ids", []))
    if requested - resolved:
        return clarify("member")
    if action.name == "check_availability" and slot and slot.title is None:
        # Use only the requested window and complete set of exact lookups.
        assert isinstance(slot.window, dict)
        return validate(
            Action(action.name, {**slot.window, "member_ids": sorted(resolved)}),
            tools,
        )
    return action


def validate_choice(
    tools: dict[str, Tool],
    confirm_writes: bool,
    turn: Turn,
    slot: SlotRequest | None,
    action: Action,
    offered: dict[str, Tool],
) -> Action:
    """Enforce the actual step catalog and keep replay keys under server control."""
    if {"operation_id", "expected_version"} & action.arguments.keys():
        raise Rejected("invalid")
    if action.name == "list_appointments" and (listing := calendar_request(turn)):
        # The planner chooses the tool. Derive the complete local day
        # here, avoiding invented date strings and truncated end times.
        action = listing
    arguments = action.arguments
    if action.name in MUTATIONS:
        arguments = {**arguments, "operation_id": str(uuid5(turn.turn_id, "mutation"))}
    action = validate(Action(action.name, arguments), tools)
    arguments = action.arguments
    if "appointment_id" in arguments and arguments["appointment_id"] != _target(turn):
        return clarify("appointment")
    if action.name not in offered:
        raise Rejected("invalid")
    return _constrain(tools, confirm_writes, turn, slot, action)


async def resolve_guests(
    turn: Turn,
    action: Action,
    offered: dict[str, Tool],
    read: Callable[[Action], Awaitable[Data]],
) -> Action:
    """Expand a name-based plan into verified MCP arguments. Never accept a mixed roster."""
    if "guest_names" not in action.arguments:
        return action
    args = dict(action.arguments)
    names = args.pop("guest_names")
    if (
        action.name not in {"book_appointment", "check_availability"}
        or not {action.name, "find_users"} <= offered.keys()
        or {"member_ids", "operation_id", "expected_version"} & args.keys()
        or not isinstance(names, list)
        or len(names) > MAX_NAMED_GUESTS
        or any(not isinstance(name, str) or not 1 <= len(name.strip()) <= 80 for name in names)
    ):
        raise Rejected("invalid")
    if len({name_key(n) for n in names}) != len(names):
        return clarify("member")
    ids: list[str] = []
    for name in names:
        key = name_key(name)
        if key not in turn.directory():
            lookup = Action("find_users", {"query": name.strip()})
            turn.observations.append((lookup, await read(lookup)))
        person = turn.directory()[key]
        if not person or person["id"] == str(turn.actor_id) or person["id"] in ids:
            return clarify("member")
        ids.append(person["id"])
    return Action(action.name, {**args, "member_ids": ids})
