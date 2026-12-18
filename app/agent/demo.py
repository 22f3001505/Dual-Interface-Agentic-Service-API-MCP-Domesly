"""Small, deliberately constrained offline grammar for repeatable demos and tests."""

import re
from datetime import UTC, date, datetime, timedelta
from zoneinfo import ZoneInfo

from mcp.types import Tool

from app.agent.providers import Action, Data, Turn

DAY = r"today|tomorrow|\d{4}-\d{2}-\d{2}"
CLOCK = r"(?:at |to )?(?P<hour>\d{1,2})(?::(?P<minute>\d{2}))?\s*(?P<ampm>am|pm)?"
WHEN = rf"(?:(?:on )?(?P<day>{DAY}) )?{CLOCK}"
DURATION = r"(?: for (?P<duration>\d{1,3}) (?:min(?:ute)?s?))?"
NAME = r"[a-z][a-z'-]{0,50}"
GUESTS = rf"{NAME}(?: and {NAME})?"
BOOK = re.compile(
    rf"(?:book|schedule|create) (?:a |an )?(?:meeting|appointment)"
    rf"(?: with (?P<before>{GUESTS}))?(?: {WHEN}| (?:on )?(?P<date_only>{DAY}))?"
    rf"(?: with (?P<after>{GUESTS}))?{DURATION}"
)


def clarify(topic: str) -> Action:
    return Action("clarify", {"topic": topic})


def _day(value: str | None, today: date) -> date:
    if value in {"today", "tomorrow", None}:
        return today + timedelta(days=int(value == "tomorrow"))
    return date.fromisoformat(value)


def _window(match: re.Match[str], now: datetime, previous: Data | None = None) -> Data | Action:
    zone = ZoneInfo(previous["timezone"] if previous else str(now.tzinfo))
    fields = match.groupdict()
    if not fields.get("hour") or (not previous and not fields.get("day")):
        return clarify("date_time")
    try:
        duration = timedelta(minutes=int(fields.get("duration") or 30))
        day = _day(fields.get("day"), now.astimezone(zone).date())
        if previous:
            start = datetime.fromisoformat(previous["start_at"])
            duration = datetime.fromisoformat(previous["end_at"]) - start
            if not fields["day"]:
                day = start.astimezone(zone).date()
        hour = int(fields["hour"])
        if period := fields["ampm"]:
            if not 1 <= hour <= 12:
                return clarify("date_time")
            hour = hour % 12 + (12 if period == "pm" else 0)
        elif not fields["minute"]:
            return clarify("date_time")
        start = datetime(
            day.year, day.month, day.day, hour, int(fields["minute"] or 0), tzinfo=zone
        )
        # Gaps and folds cannot be unambiguously represented by this grammar.
        if start.utcoffset() != start.replace(fold=1).utcoffset():
            return clarify("time_zone")
        end = (start.astimezone(UTC) + duration).astimezone(zone)
    except (ValueError, OverflowError):
        return clarify("date_time")
    return {"start_at": start.isoformat(), "end_at": end.isoformat(), "timezone": zone.key}


def _users(turn: Turn, names: str) -> list[str] | Action:
    lookups = {
        action.arguments["query"]: data["users"]
        for action, data in turn.observations
        if action.name == "find_users"
    }
    ids = []
    for name in names.split(" and ") if names else []:
        if name not in lookups:
            return Action("find_users", {"query": name})
        if len(lookups[name]) != 1:
            return clarify("member")
        ids.append(lookups[name][0]["id"])
    return ids


def _normalize(message: str) -> str:
    return " ".join(message.lower().strip(" .!?").split()).removeprefix("please ")


class DemoProvider:
    confirm_writes = False

    async def choose(self, turn: Turn, tools: dict[str, Tool]) -> Action:
        text = _normalize(turn.message)
        resumed = False
        if turn.state.get("clarification") == "date_time":
            # Older conversations can resume from their previous user message.
            previous = turn.state.get("booking_draft") or next(
                (m["content"] for m in reversed(turn.history) if m["role"] == "user"), ""
            )
            draft = BOOK.fullmatch(_normalize(previous))
            if draft and (re.fullmatch(WHEN + DURATION, text) or re.fullmatch(DAY, text)):
                guests = draft["before"] or draft["after"]
                title = "book a meeting" + (f" with {guests}" if guests else "")
                if draft["date_only"] and re.fullmatch(CLOCK + DURATION, text):
                    text = draft["date_only"] + " " + text
                elif draft["hour"] and re.fullmatch(DAY, text):
                    clock = draft["hour"] + (f":{draft['minute']}" if draft["minute"] else "")
                    text += f" at {clock}" + (draft["ampm"] or "")
                if draft["duration"] and " for " not in text:
                    text += f" for {draft['duration']} minutes"
                text = title + " " + text
                resumed = True

        if not resumed:
            turn.state.pop("booking_draft", None)
        last, result = turn.observations[-1] if turn.observations else (Action(""), {})
        booking = BOOK.fullmatch(text)
        available = re.fullmatch(
            rf"is (?P<person>{NAME}) (?:free|available) {WHEN}{DURATION}", text
        )
        if booking or available:
            match = booking or available
            assert match
            if last.name == "check_availability" and (available or not result["available"]):
                return Action("answer")
            window = _window(match, turn.now)
            if isinstance(window, Action):
                if booking and window.arguments["topic"] == "date_time":
                    # Keep the date the user meant even if a later reply crosses midnight.
                    field = "date_only" if booking["date_only"] else "day"
                    relative = booking[field]
                    if relative in {"today", "tomorrow"}:
                        begin, end = booking.span(field)
                        date_text = _day(relative, turn.now.date()).isoformat()
                        text = text[:begin] + date_text + text[end:]
                    turn.state["booking_draft"] = text
                return window
            if booking and match["before"] and match["after"]:
                return clarify("member")
            names = (match["before"] or match["after"] or "") if booking else match["person"]
            people = _users(turn, names)
            if isinstance(people, Action):
                return people
            window["member_ids"] = people
            if last.name != "check_availability":
                return Action("check_availability", window)
            return Action("book_appointment", {"title": "Meeting", **window})

        appointment = turn.state.get("last_appointment_id")
        ref = {"appointment_id": appointment}
        move = re.fullmatch(
            rf"(?:move|reschedule) (?:it|(?:the |that )?(?:appointment|meeting)) (?:to )?{WHEN}",
            text,
        )
        if move and appointment:
            if last.name != "get_appointment":
                return Action("get_appointment", ref)
            changed = _window(move, turn.now, result)
            if isinstance(changed, Action):
                return changed
            return Action("reschedule_appointment", {**ref, **changed})

        member = re.fullmatch(
            rf"(add|invite|remove|make|update) ({NAME})(?: (?:as |to )?(optional|required))?"
            r"(?: (?:to|from) (?:it|(?:that |the )?(?:meeting|appointment)))?",
            text,
        )
        if member and appointment:
            people = _users(turn, member[2])
            if isinstance(people, Action):
                return people
            args = {**ref, "user_id": people[0]}
            if member[1] == "remove":
                return Action("remove_meeting_member", args)
            if member[1] in {"make", "update"} and not member[3]:
                return clarify("intent")
            name = "add" if member[1] in {"add", "invite"} else "update"
            return Action(f"{name}_meeting_member", {**args, "role": member[3] or "required"})

        if last.name:
            return Action("answer")
        if re.fullmatch(r"cancel (?:it|(?:that |the )?(?:meeting|appointment))", text):
            return Action("cancel_appointment", ref) if appointment else clarify("appointment")
        if re.fullmatch(
            r"who(?: is|'s) (?:attending|coming|invited)|(?:show|list) (?:the )?(?:members|participants|attendees)",
            text,
        ):
            return Action("list_meeting_members", ref) if appointment else clarify("appointment")
        if show := re.fullmatch(r"show (?:meeting |appointment )?([a-f0-9-]{36})", text):
            return Action("get_appointment", {"appointment_id": show[1]})
        if text in {"show it", "show that meeting", "show the meeting", "meeting details"}:
            return Action("get_appointment", ref) if appointment else clarify("appointment")
        if listing := re.fullmatch(
            r"(?:(?:list|show) (?:my )?|what (?:are my )?)(?:meetings|appointments)"
            r"(?: do i have)?(?: (today|tomorrow|next week))?",
            text,
        ):
            start = turn.now
            args = {"status": "scheduled"}
            if interval := listing[1]:
                start = start.replace(hour=0, minute=0, second=0, microsecond=0)
                if interval == "next week":
                    start += timedelta(days=7 - start.weekday())
                elif interval == "tomorrow":
                    start += timedelta(days=1)
                args["end_at"] = (
                    start + timedelta(days=7 if interval == "next week" else 1)
                ).isoformat()
            return Action("list_appointments", {**args, "start_at": start.isoformat()})
        if move or member:
            return clarify("appointment")
        if text in {"add", "remove", "invite"}:
            return clarify("member")
        return clarify("intent")
