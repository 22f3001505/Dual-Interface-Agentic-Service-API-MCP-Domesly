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
SEPARATOR = r"(?: and |, ?)"
GUESTS = rf"{NAME}(?:{SEPARATOR}{NAME})?"
# Stop an unquoted title at the first scheduling clause. Backtracking into
# "with ..." could otherwise turn malformed guest lists into solo bookings.
TITLE = rf'"[^"]+"|(?>[^"]+?(?= (?:with |on |at |for |{DAY}\b)|$))'
BOOK = re.compile(
    rf"(?:book|schedule|create) (?:a |an )?(?:meeting|appointment|call)"
    rf"(?: (?:titled|called) (?P<title>{TITLE}))?"
    rf"(?: with (?P<before>{GUESTS}))?(?: {WHEN}| (?:on )?(?P<date_only>{DAY}))?"
    rf"(?: with (?P<after>{GUESTS}))?{DURATION}",
    re.IGNORECASE,
)
MOVE = re.compile(
    rf"(?:move|reschedule) (?:it|(?:the |that )?(?:appointment|meeting))"
    rf"(?: (?:to )?(?:{WHEN}|(?:on )?(?P<date_only>{DAY})))?"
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
            if ("title" in fields or previous) and 1 <= hour <= 12:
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
    for name in re.split(SEPARATOR, names.lower()) if names else []:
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


def _resume_booking(turn: Turn, text: str) -> str:
    """Merge only a date or clock answer into an incomplete booking."""
    if turn.state.get("clarification") not in {"date_time", "clock_period", "time_zone"}:
        return text
    previous = turn.state.get("booking_draft") or next(
        (m["content"] for m in reversed(turn.history) if m["role"] == "user"), ""
    )
    draft = BOOK.fullmatch(_booking_text(previous))
    if not draft or (draft["before"] and draft["after"]):
        return text
    if turn.state["clarification"] == "clock_period" and text.lower() in {"am", "pm"}:
        text = draft["hour"] + " " + text
    day_only = re.fullmatch(DAY, text, flags=re.I)
    if not (re.fullmatch(WHEN + DURATION, text, flags=re.I) or day_only):
        turn.state.pop("booking_draft", None)
        return text

    prefix = "book a meeting"
    if draft["title"]:
        prefix += f" titled {draft['title']}"
    if guests := draft["before"] or draft["after"]:
        prefix += f" with {guests}"
    day = draft["date_only"] or draft["day"]
    if day and re.fullmatch(CLOCK + DURATION, text, flags=re.I):
        text = day + " " + text
    elif draft["hour"] and day_only:
        clock = draft["hour"] + (f":{draft['minute']}" if draft["minute"] else "")
        text += f" at {clock}" + (draft["ampm"] or "")
    if draft["duration"] and " for " not in text.lower():
        text += f" for {draft['duration']} minutes"
    return prefix + " " + text


def _booking(turn: Turn, match: re.Match[str], last: Action, result: Data) -> Action:
    booking = match.re is BOOK
    if booking and match["before"] and match["after"]:
        return clarify("member")
    if last.name == "check_availability" and (not booking or not result["available"]):
        return Action("answer")
    window = _window(match, turn.now)
    if isinstance(window, Action):
        if booking:
            # Keep the date the user meant even if a later reply crosses midnight.
            text = match.string
            field = "date_only" if match["date_only"] else "day"
            relative = (match[field] or "").lower()
            if relative in {"today", "tomorrow"}:
                begin, end = match.span(field)
                text = text[:begin] + _day(relative, turn.now.date()).isoformat() + text[end:]
            turn.state["booking_draft"] = text
        return window
    names = (match["before"] or match["after"] or "") if booking else match["person"]
    people = _users(turn, names)
    if isinstance(people, Action):
        return people
    window["member_ids"] = people
    if last.name != "check_availability":
        return Action("check_availability", window)
    title = (match["title"] or "Meeting").strip('"')
    return Action("book_appointment", {"title": title, **window})


def _move(turn: Turn, text: str, last: Action, result: Data) -> Action | None:
    """Bind a short time clarification to the verified meeting and version."""
    draft = turn.state.get("move_draft")
    if draft:
        clock = text
        if turn.state.get("clarification") == "clock_period" and text in {"am", "pm"}:
            clock = draft["hour"] + " " + text
        if re.fullmatch(CLOCK, clock):
            clock = draft["day"] + " " + clock
        if turn.now.timestamp() <= draft["expires"] and re.fullmatch(WHEN, clock):
            text = "move it to " + clock
            turn.state["last_appointment_id"] = draft["id"]
        else:
            turn.state.pop("move_draft", None)
            draft = None
    move = MOVE.fullmatch(text)
    if not move:
        return None
    if not (appointment := turn.state.get("last_appointment_id")):
        return clarify("appointment")
    ref = {"appointment_id": appointment}
    if last.name != "get_appointment":
        return Action("get_appointment", ref)
    turn.state.pop("move_draft", None)
    if draft and result["version"] != draft["version"]:
        return clarify("appointment")
    changed = _window(move, turn.now, result)
    if isinstance(changed, Action):
        zone = ZoneInfo(result["timezone"])
        try:
            day = (
                _day(value, turn.now.astimezone(zone).date())
                if (value := move["day"] or move["date_only"])
                else datetime.fromisoformat(result["start_at"]).astimezone(zone).date()
            )
        except ValueError:
            return changed
        turn.state["move_draft"] = {
            "id": result["id"],
            "version": result["version"],
            "day": day.isoformat(),
            "hour": move["hour"],
            "expires": turn.now.timestamp() + 300,
        }
        return changed
    return Action("reschedule_appointment", {**ref, **changed})


class DemoProvider:
    confirm_writes = False

    async def choose(self, turn: Turn, tools: dict[str, Tool]) -> Action:
        text = _booking_text(turn.message)
        last, result = turn.observations[-1] if turn.observations else (Action(""), {})
        if move := _move(turn, text.lower(), last, result):
            return move
        if booking := BOOK.fullmatch(_resume_booking(turn, text)):
            return _booking(turn, booking, last, result)
        text = text.lower()
        if available := re.fullmatch(
            rf"is (?P<person>{NAME}) (?:free|available) {WHEN}{DURATION}", text
        ):
            return _booking(turn, available, last, result)

        appointment = turn.state.get("last_appointment_id")
        ref = {"appointment_id": appointment}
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
        if member:
            return clarify("appointment")
        if text in {"add", "remove", "invite"}:
            return clarify("member")
        return clarify("intent")
