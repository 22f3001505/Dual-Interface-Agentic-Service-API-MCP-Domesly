"""Render typed observations and server-defined errors. Never relay model prose."""

from datetime import datetime
from zoneinfo import ZoneInfo

from app.agent.providers import Action, Data

ERRORS = {
    "conflict": "That time or member conflicts with the current schedule.",
    "forbidden": "Only the organizer can change that meeting.",
    "not_found": "I couldn't find that meeting or participant.",
    "invalid_state": "No change was made. Check the current meeting status, time and members.",
    "version_conflict": "The meeting has changed. Please review it and try again.",
    "validation": "Please check the meeting details, date, timezone and duration.",
    "idempotency_conflict": "That request ID was already used for a different change.",
    "operation_expired": (
        "This ID belongs to a committed change. Its saved result expired. "
        "Check your calendar before trying again."
    ),
    "unavailable": "The scheduling service is unavailable. Please try again.",
    "invalid": "I couldn't verify that request. Please clarify what you want to do.",
    "provider": "The scheduling assistant couldn't interpret the request. Please try again.",
    "limit": "I reached the action limit. Please ask for one change at a time.",
}


def _clock(value: datetime, *, offset: bool) -> str:
    seconds = ":%S.%f" if value.microsecond else ":%S" if value.second else ""
    return value.strftime("%I:%M" + seconds + " %p" + (" UTC%z" if offset else ""))


def _when(data: Data) -> str:
    zone = ZoneInfo(data["timezone"])
    start = datetime.fromisoformat(data["start_at"]).astimezone(zone)
    end = datetime.fromisoformat(data["end_at"]).astimezone(zone)
    # A repeated local hour can describe two different instants, even when
    # the entire appointment takes place on one side of the transition.
    offset = start.utcoffset() != end.utcoffset() or any(
        value.utcoffset() != value.replace(fold=1 - value.fold).utcoffset()
        for value in (start, end)
    )
    end_day = f"{end:%Y-%m-%d} " if start.date() != end.date() else ""
    return (
        f"{start:%Y-%m-%d} {_clock(start, offset=offset)}–"
        f"{end_day}{_clock(end, offset=offset)} {zone.key}"
    )


def preview(action: Action, meeting: Data, names: dict[str, str]) -> str:
    args = action.arguments
    target = f"the meeting on {_when(meeting)} ({meeting['id']})" if meeting else ""
    if action.name == "book_appointment":
        members = ", ".join(names[user] for user in args.get("member_ids", []))
        proposal = f"Book “{args['title']}” on {_when(args)}" + (
            f" with {members}" if members else ""
        )
    elif action.name == "reschedule_appointment":
        proposal = f"Move {target} to {_when(args)}"
    elif action.name == "cancel_appointment":
        proposal = f"Cancel {target}"
    else:
        verb = {
            "add_meeting_member": "Add",
            "remove_meeting_member": "Remove",
            "update_meeting_member": "Update",
        }[action.name]
        role = f" as {args.get('role', 'required')}" if verb != "Remove" else ""
        proposal = f"{verb} {names[args['user_id']]}{role} for {target}"
    return f"{proposal}? Reply yes or no within 5 minutes and include the returned proposal_id."


def render(action: Action, data: Data, *, names: dict[str, str] | None = None) -> str:
    name = action.name
    if name == "find_users":
        return ", ".join(user["name"] for user in data["users"]) or "No matching users."
    if name == "check_availability":
        status = "available" if data["available"] else "unavailable"
        guests = [(names or {})[user] for user in action.arguments.get("member_ids", [])]
        group = "you and " + ", ".join(guests) if guests else "you"
        return f"The slot on {_when(action.arguments)} is {status} for {group}."
    if name == "appointment_history":
        events = "\n".join(f"{event['created_at']} {event['tool']}" for event in data["events"])
        return f"History for {action.arguments['appointment_id']}\n{events or 'No events yet.'}"
    if name == "list_appointments":
        meetings = data["appointments"]
        return (
            "\n".join(f"{m['title']} ({m['status']}) · {_when(m)} · {m['id']}" for m in meetings)
            or "No matching meetings."
        )
    attendees = ", ".join(f"{m['name']} ({m['role']})" for m in data["members"])
    if name == "list_meeting_members":
        return f"Attending: {attendees}."
    headline = {
        "book_appointment": "Meeting booked",
        "cancel_appointment": "Meeting cancelled",
        "reschedule_appointment": "Meeting rescheduled",
        "add_meeting_member": "Member added",
        "update_meeting_member": "Member role updated",
        "remove_meeting_member": "Member removed",
        "get_appointment": f"{data['title']} ({data['status']})",
    }[name]
    return f"{headline} · {_when(data)}. Members: {attendees}. ID {data['id']}."
