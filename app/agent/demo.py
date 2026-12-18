"""Small, deliberately constrained offline grammar for repeatable demos and tests."""

import re
from datetime import UTC, date, datetime, timedelta
from zoneinfo import ZoneInfo

from mcp.types import Tool

from app.agent.providers import Action, Data, Turn

DAY = r"today|tomorrow|\d{4}-\d{2}-\d{2}"
HOUR_WORDS = dict(
    zip(
        "one two three four five six seven eight nine ten eleven twelve".split(),
        range(1, 13),
        strict=True,
    )
)
HOUR = r"\d{1,2}|" + "|".join(HOUR_WORDS)
CLOCK = rf"(?:at |to )?(?P<hour>{HOUR})(?::(?P<minute>\d{{2}}))?\s*(?P<ampm>am|pm)?"
WHEN = rf"(?:(?:on )?(?P<day>{DAY}) )?{CLOCK}"
DURATION = r"(?: for (?P<duration>\d{1,3}) (?:min(?:ute)?s?))?"
NAME = r"[a-z][a-z'-]{0,50}"
GUESTS = rf"{NAME}(?: and {NAME})?"
BOOK = re.compile(
    rf"(?:book|schedule|create) (?:a |an )?(?:meeting|appointment|call)"
    rf'(?: (?:titled|called) (?P<title>"[^"]+"|[^"]+?)(?= (?:with |on |at |for |{DAY})|$))?'
    rf"(?: with (?P<before>{GUESTS}))?(?: {WHEN}| (?:on )?(?P<date_only>{DAY}))?"
    rf"(?: with (?P<after>{GUESTS}))?{DURATION}",
    re.IGNORECASE,
)
LEADING_DURATION = re.compile(
    r"^(?P<verb>book|schedule|create) (?:an? )?(?P<minutes>\d{1,3})[- ]minutes? "
    r"(?P<kind>meeting|appointment|call)\b",
    re.IGNORECASE,
)


def clarify(topic: str) -> Action:
    return Action("clarify", {"topic": topic})


def _day(value: str | None, today: date) -> date:
    value = value.lower() if value else None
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
        hour_text = fields["hour"].lower()
        hour = HOUR_WORDS[hour_text] if hour_text in HOUR_WORDS else int(hour_text)
        if period := fields["ampm"]:
            if not 1 <= hour <= 12:
                return clarify("date_time")
            hour = hour % 12 + (12 if period.lower() == "pm" else 0)
        elif not fields["minute"]:
            if "title" in fields and 1 <= hour <= 12:
                return clarify("clock_period")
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
    for name in names.lower().split(" and ") if names else []:
        if name not in lookups:
            return Action("find_users", {"query": name})
        if len(lookups[name]) != 1:
            return clarify("member")
        ids.append(lookups[name][0]["id"])
    return ids


def _booking_text(message: str) -> str:
    text = " ".join(message.strip(" .!?").split())
    text = re.sub(r"^(?:(?:please|can you|could you|would you) )+", "", text, flags=re.I)
    if match := LEADING_DURATION.match(text):
        return (
            f"{match['verb']} a {match['kind']}"
            + text[match.end() :]
            + f" for {match['minutes']} minutes"
        )
    if match := re.match(r"^pencil in half an hour\b", text, flags=re.I):
        return "book a meeting" + text[match.end() :] + " for 30 minutes"
    return text


class DemoProvider:
    confirm_writes = False

    async def choose(self, turn: Turn, tools: dict[str, Tool]) -> Action:
        text = _booking_text(turn.message)
        resumed = False
        if turn.state.get("clarification") in {"date_time", "clock_period"}:
            # Older conversations can resume from their previous user message.
            previous = turn.state.get("booking_draft") or next(
                (m["content"] for m in reversed(turn.history) if m["role"] == "user"), ""
            )
            draft = BOOK.fullmatch(_booking_text(previous))
            if draft and draft["hour"] and text.lower() in {"am", "pm"}:
                text = draft["hour"] + " " + text
            clock_only = re.fullmatch(CLOCK + DURATION, text, flags=re.I)
            day_only = re.fullmatch(DAY, text, flags=re.I)
            if draft and (re.fullmatch(WHEN + DURATION, text, flags=re.I) or day_only):
                guests = draft["before"] or draft["after"]
                prefix = "book a meeting"
                if draft["title"]:
                    prefix += f" titled {draft['title']}"
                if guests:
                    prefix += f" with {guests}"
                if (day := draft["date_only"] or draft["day"]) and clock_only:
                    text = day + " " + text
                elif draft["hour"] and day_only:
                    clock = draft["hour"] + (f":{draft['minute']}" if draft["minute"] else "")
                    text += f" at {clock}" + (draft["ampm"] or "")
                if draft["duration"] and " for " not in text.lower():
                    text += f" for {draft['duration']} minutes"
                text = prefix + " " + text
                resumed = True

        if not resumed:
            turn.state.pop("booking_draft", None)
        last, result = turn.observations[-1] if turn.observations else (Action(""), {})
        booking = BOOK.fullmatch(text)
        booking_text = text
        text = text.lower()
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
                if booking and window.arguments["topic"] in {"date_time", "clock_period"}:
                    # Keep the date the user meant even if a later reply crosses midnight.
                    field = "date_only" if booking["date_only"] else "day"
                    relative = (booking[field] or "").lower()
                    if relative in {"today", "tomorrow"}:
                        begin, end = booking.span(field)
                        date_text = _day(relative, turn.now.date()).isoformat()
                        booking_text = booking_text[:begin] + date_text + booking_text[end:]
                    turn.state["booking_draft"] = booking_text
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
            title = (match["title"] or "Meeting").strip('"')
            return Action("book_appointment", {"title": title, **window})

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
