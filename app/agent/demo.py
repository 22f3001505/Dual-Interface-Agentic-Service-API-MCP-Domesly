"""Small, deliberately constrained offline planner for repeatable demos and tests."""

import re

from mcp.types import Tool

from app.agent.intent import (
    SlotRequest,
    calendar_request,
    cancel_request,
    clarify,
    command_text,
    guest_names,
    member_request,
    missing_member,
    plan_move,
    roster_request,
    schedule_request,
)
from app.agent.providers import Action, Data, Turn


def _users(turn: Turn, names: tuple[str, ...]) -> list[str] | Action:
    lookups = turn.directory()
    ids = []
    for name in names:
        if name not in lookups:
            return Action("find_users", {"query": name})
        if not (person := lookups[name]) or person["id"] in ids:
            return clarify("member")
        ids.append(person["id"])
    return ids


def _booking(turn: Turn, slot: SlotRequest, last: Action, result: Data) -> Action:
    if last.name == "check_availability" and (slot.title is None or not result["available"]):
        return Action("answer")
    if isinstance(slot.window, Action):
        return slot.window
    people = _users(turn, slot.guests)
    if isinstance(people, Action):
        return people
    window = {**slot.window, "member_ids": people}
    if last.name != "check_availability":
        return Action("check_availability", window)
    return Action("book_appointment", {"title": slot.title, **window})


class DemoProvider:
    confirm_writes = False

    async def choose(self, turn: Turn, tools: dict[str, Tool]) -> Action:
        last, result = turn.observations[-1] if turn.observations else (Action(""), {})
        if move := plan_move(turn):
            return move
        if booking := schedule_request(turn):
            return _booking(turn, booking, last, result)
        text = command_text(turn.message).lower()

        appointment = turn.state.get("last_appointment_id")
        ref = {"appointment_id": appointment}
        member = member_request(turn)
        if member and appointment:
            names = guest_names(member[2])
            if len(names) != 1:
                return clarify("member_change")
            people = _users(turn, names)
            if isinstance(people, Action):
                return people
            args = {**ref, "user_id": people[0]}
            if member[1] == "remove":
                if member[3]:
                    return clarify("intent")
                return Action("remove_meeting_member", args)
            if member[1] in {"make", "update"} and not member[3]:
                return clarify("intent")
            name = "add" if member[1] in {"add", "invite"} else "update"
            return Action(f"{name}_meeting_member", {**args, "role": member[3] or "required"})

        if last.name:
            return Action("answer")
        if cancel_request(turn):
            return Action("cancel_appointment", ref) if appointment else clarify("appointment")
        if roster_request(turn):
            return Action("list_meeting_members", ref) if appointment else clarify("appointment")
        if show := re.fullmatch(r"show (?:meeting |appointment )?([a-f0-9-]{36})", text):
            return Action("get_appointment", {"appointment_id": show[1]})
        if text in {"show it", "show that meeting", "show the meeting", "meeting details"}:
            return Action("get_appointment", ref) if appointment else clarify("appointment")
        if listing := calendar_request(turn):
            return listing
        if member:
            return clarify("appointment")
        if missing_member(turn):
            return clarify("member" if appointment else "appointment")
        return clarify("intent")
