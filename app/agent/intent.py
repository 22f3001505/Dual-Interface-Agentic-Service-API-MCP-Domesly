"""Explicit scheduling requests and narrow follow-ups shared by both planners."""

import re
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from zoneinfo import ZoneInfo

from app.agent.focus import clear_focus, select_focus
from app.agent.turn import Action, Data, Turn, name_key
from app.identity import USERS

MEETING_ID = r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}"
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
LENGTH = (
    rf"(?P<duration>\d{{1,3}}|{'|'.join(HOUR_WORDS)}|an)[- ](?P<unit>min(?:ute)?s?|hours?|hrs?)"
)
DURATION = rf"(?: for {LENGTH})?"
NAME = r"[a-z][a-z'-]{0,50}"
SEPARATOR = r"(?: and |, ?)"
GUESTS = rf"{NAME}(?:{SEPARATOR}{NAME})?"
# Stop an unquoted title at the first scheduling clause. Backtracking into
# "with ..." could otherwise turn malformed guest lists into solo bookings.
TITLE = rf'"[^"]+"|(?>[^"]+?(?= (?:with |on |at |for |{DAY}\b)|$))'
# Require quotes for literal names, conditions or instructions inside a title.
TITLE_RESERVED = {name_key(name) for name in USERS} | set(
    (
        "with invite inviting add adding include including guest guests attendee attendees "
        "if unless otherwise or instead except only provided when then cancel move reschedule"
    ).split()
)
BOOK = re.compile(
    r"(?:(?:book|schedule|create) (?:a |an )?(?:meeting|appointment|call)"
    r"|(?:book|schedule)(?= with ))"
    rf"(?: (?:titled|called) (?P<title>{TITLE}))?"
    rf"(?: with (?P<before>{GUESTS}))?(?: {WHEN}| (?:on )?(?P<date_only>{DAY}))?"
    rf"(?: with (?P<after>{GUESTS}))?{DURATION}",
    re.IGNORECASE,
)
BOOK_VERB = re.compile(r"^(?:book|schedule|arrange|create|pencil in|set up|reserve)\b")
# Bind the participants independently of whether we can parse the date.
AVAILABILITY_HEAD = re.compile(
    rf"(?:(?:when )?(?:is|are|am|would|will|can|could|might|should|shall|may)|check (?:if|whether)) "
    rf"(?P<person>{GUESTS}) (?:(?:(?:be|is|are|am) )?(?:free|available)|(?:can )?meet)\b",
    re.IGNORECASE,
)
AVAILABLE = re.compile(
    rf"{AVAILABILITY_HEAD.pattern}(?: {WHEN}| (?:on )?(?P<date_only>{DAY}))?{DURATION}",
    re.IGNORECASE,
)
MEMBER = re.compile(
    rf"(add|invite|remove|make|update) ({GUESTS})(?: (?:as |to )?(optional|required))?"
    r"(?: (?:to|from) (?:it|(?:that |the )?(?:meeting|appointment)))?",
    re.IGNORECASE,
)
MOVE = re.compile(
    rf"(?:move|reschedule) (?:it|(?:the |that |this |my )?(?:appointment|meeting|call))"
    rf"(?: (?:(?:to|for) )?(?:{WHEN}|(?:on )?(?P<date_only>{DAY})))?"
)
LEADING_DURATION = re.compile(
    rf"^(?P<verb>book|schedule|create) (?:an? )?{LENGTH} "
    r"(?P<kind>meeting|appointment|call)\b",
    re.IGNORECASE,
)


TIME_TOPICS = {"date_time", "clock_period", "time_zone"}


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
        value = (fields.get("duration") or "30").lower()
        count = 1 if value == "an" else HOUR_WORDS.get(value) or int(value)
        hours = (fields.get("unit") or "").lower().startswith("h")
        duration = timedelta(minutes=count * 60 if hours else count)
        # A dated request uses the conversation's wall clock. A clock-only
        # move keeps the appointment's original local day and timezone.
        clock_zone = now.tzinfo if fields.get("day") else zone
        day = _day(fields.get("day"), now.date())
        if previous:
            start = datetime.fromisoformat(previous["start_at"])
            duration = datetime.fromisoformat(previous["end_at"]) - start
            if not fields["day"]:
                day = start.astimezone(zone).date()
        hour_text = fields["hour"].lower()
        hour = HOUR_WORDS[hour_text] if hour_text in HOUR_WORDS else int(hour_text)
        if fields["minute"] and int(fields["minute"]) >= 60:
            return clarify("date_time")
        if period := fields["ampm"]:
            if not 1 <= hour <= 12:
                return clarify("date_time")
            hour = hour % 12 + (12 if period.lower() == "pm" else 0)
        elif not fields["minute"] or not re.fullmatch(r"\d{2}", hour_text):
            # Only an explicit HH:MM clock selects 24-hour time. A bare
            # "3:30" needs the same clarification as "3" before a write.
            if 1 <= hour <= 12:
                return clarify("clock_period")
            return clarify("date_time")
        start = datetime(
            day.year, day.month, day.day, hour, int(fields["minute"] or 0), tzinfo=clock_zone
        )
        # Gaps and folds cannot be unambiguously represented by this grammar.
        if start.utcoffset() != start.replace(fold=1).utcoffset():
            return clarify("time_zone")
        start = start.astimezone(zone)
        end = (start.astimezone(UTC) + duration).astimezone(zone)
    except (ValueError, OverflowError):
        return clarify("date_time")
    return {"start_at": start.isoformat(), "end_at": end.isoformat(), "timezone": zone.key}


def command_text(message: str) -> str:
    # Normalize command separators without rewriting a quoted meeting title.
    text = re.sub(r'("[^"]*")|\s+', lambda m: m[1] or " ", message).strip(" .!?")
    text = re.sub(r"^(?:(?:please|can you|could you|would you) )+", "", text, flags=re.I)
    if match := LEADING_DURATION.match(text):
        return (
            f"{match['verb']} a {match['kind']}"
            + text[match.end() :]
            + f" for {match['duration']} {match['unit']}"
        )
    if match := re.match(r"^pencil in half an hour\b", text, flags=re.I):
        return "book a meeting" + text[match.end() :] + " for 30 minutes"
    return text


def negated_request(message: str) -> bool:
    """A negative instruction cancels an open proposal, never authorizes an edit."""
    command = re.sub(r'"[^"]*"', "", command_text(message)).lower()
    return bool(
        re.search(r"\b(?:do not|don['’]t|dont|never|avoid|not)\b", command)
        or re.match(r"^(?:no|stop)\b", command)
    )


def read_request(message: str) -> bool:
    """Keep informational questions read-only even if the date or title is unfamiliar."""
    return bool(
        re.match(
            r"^(?:show|list|look up|find|tell|check|what|who|when|where|why|how|which|is|are|do|does)\b",
            command_text(message),
            flags=re.I,
        )
    )


def _clock_text(hour: str, minute: str | None) -> str:
    return f"{hour}:{minute}" if minute else hour


def _resume_schedule(turn: Turn, text: str) -> str:
    """Merge only a date or clock answer into an incomplete booking or availability check."""
    previous = turn.state.get("booking_draft") or turn.state.get("availability_draft")
    if not isinstance(previous, str) or not previous:
        return text
    draft = BOOK.fullmatch(previous) or AVAILABLE.fullmatch(previous)
    if not draft or (draft.re is BOOK and draft["before"] and draft["after"]):
        return text
    if turn.state.get("clarification") == "member":
        # Replace only a unique unresolved name. Re-run MCP directory checks
        # for the full roster, including guests retained from the draft.
        known = {name_key(name) for name in USERS}
        if name_key(text) in known:
            field = "person" if draft.re is AVAILABLE else "before" if draft["before"] else "after"
            guests = list(guest_names(draft[field] or ""))
            missing = [i for i, guest in enumerate(guests) if guest not in known | {"i", "me"}]
            if len(missing) == 1 and name_key(text) not in guests:
                guests[missing[0]] = text
                start, end = draft.span(field)
                return previous[:start] + " and ".join(guests) + previous[end:]
        return text
    if turn.state.get("clarification") not in TIME_TOPICS:
        return text
    if (
        draft["hour"]
        and turn.state["clarification"] == "clock_period"
        and text.lower() in {"am", "pm"}
    ):
        text = _clock_text(draft["hour"], draft["minute"]) + " " + text
    day_only = re.fullmatch(DAY, text, flags=re.I)
    if not (re.fullmatch(WHEN + DURATION, text, flags=re.I) or day_only):
        return text

    if draft.re is AVAILABLE:
        prefix = f"is {draft['person']} free"
    else:
        prefix = "book a meeting"
        if draft["title"]:
            prefix += f" titled {draft['title']}"
        if original_guests := draft["before"] or draft["after"]:
            prefix += f" with {original_guests}"
    day = draft["date_only"] or draft["day"]
    if day and re.fullmatch(CLOCK + DURATION, text, flags=re.I):
        text = day + " " + text
    elif draft["hour"] and day_only:
        clock = _clock_text(draft["hour"], draft["minute"])
        text += f" at {clock}" + (draft["ampm"] or "")
    if draft["duration"] and " for " not in text.lower():
        text += f" for {draft['duration']} {draft['unit']}"
    return prefix + " " + text


@dataclass(frozen=True)
class SlotRequest:
    draft: str
    guests: tuple[str, ...]
    window: Data | Action
    title: str | None
    expires: float

    def matches(self, args: Data) -> bool:
        window = self.window
        return (
            isinstance(window, dict)
            and window["timezone"] == args["timezone"]
            and all(
                datetime.fromisoformat(window[k]) == datetime.fromisoformat(args[k])
                for k in ("start_at", "end_at")
            )
        )


def guest_names(text: str) -> tuple[str, ...]:
    return tuple(re.split(SEPARATOR, name_key(text))) if text else ()


def direct_booking(message: str) -> bool:
    """Keep alternatives, conditions and multi-action requests on the full planner."""
    text = re.sub(r'"[^"]*"', "", command_text(message)).lower()
    return bool(
        BOOK_VERB.match(text)
        and not re.search(r"\b(?:or|if|unless|instead|cancel|move|reschedule|another)\b", text)
    )


def quoted_title(message: str) -> str | None:
    titles = re.findall(r'\b(?:titled|called|use exactly)\s+"([^"]+)"', message, re.I)
    return titles[0] if len(titles) == 1 else None


def _day_before_clock(text: str) -> str:
    """Normalize 'at 5 PM tomorrow' before applying the full booking or move grammar."""
    alternate = re.fullmatch(
        rf"(?P<question>.+?) (?P<clock>{CLOCK}) (?:on )?(?P<day>{DAY})(?P<length>{DURATION})",
        text,
        re.I,
    )
    if not alternate:
        return text
    return "{question} {day} {clock}{length}".format_map(alternate.groupdict())


def schedule_request(turn: Turn) -> SlotRequest | None:
    """Recognizable requests constrain the allowed participant set and time in either mode."""
    current = command_text(turn.message)
    # Older conversations lack a deadline. A partial response must never
    # authorize a booking from an unbounded or expired draft.
    deadline = turn.state.get("schedule_expires") or 0
    text = _resume_schedule(turn, current) if deadline > turn.now.timestamp() else current
    expires = deadline if text != current else turn.now.timestamp() + 300
    match = BOOK.fullmatch(text) or AVAILABLE.fullmatch(text)
    if not match:
        normalized = _day_before_clock(text)
        if normalized == text:
            return None
        text = normalized
        match = BOOK.fullmatch(text) or AVAILABLE.fullmatch(text)
        if not match:
            return None
    if match.re is BOOK:
        title = match["title"] or "Meeting"
        if title.startswith('"'):
            title = title[1:-1]
        elif any(not word.isalnum() or name_key(word) in TITLE_RESERVED for word in title.split()):
            # A malformed title must not fall through to a more permissive planner.
            return SlotRequest(text, (), clarify("intent"), title, expires)
        guests = guest_names(match["before"] or "") + guest_names(match["after"] or "")
    else:
        title = None
        guests = tuple(n for n in guest_names(match["person"]) if n not in {"i", "me"})
    window = _window(match, turn.now)
    if len(set(guests)) != len(guests) or (
        title is not None and match["before"] and match["after"]
    ):
        window = clarify("member")
    # Keep the date the user meant even if a later reply crosses midnight.
    field = "date_only" if match["date_only"] else "day"
    relative = (match[field] or "").lower()
    if relative in {"today", "tomorrow"}:
        begin, end = match.span(field)
        text = text[:begin] + _day(relative, turn.now.date()).isoformat() + text[end:]
    return SlotRequest(text, guests, window, title, expires)


def member_request(turn: Turn) -> re.Match[str] | None:
    return MEMBER.fullmatch(command_text(turn.message).lower())


def inspection_request(turn: Turn) -> Action | None:
    """Bind a direct details or history read to the requested meeting."""
    text = command_text(turn.message).lower()
    explicit = re.fullmatch(
        r"show (?:(?P<history>(?:the )?history (?:of|for)) )?"
        rf"(?:(?:meeting|appointment) )?(?P<id>{MEETING_ID})",
        text,
    )
    if explicit:
        target = explicit["id"]
        history = bool(explicit["history"])
    else:
        history = text in {
            "show history",
            "show its history",
            "show the history",
            "meeting history",
        }
        if not history and text not in {
            "show it",
            "show that meeting",
            "show the meeting",
            "meeting details",
            "show that appointment",
            "show the appointment",
            "appointment details",
        }:
            return None
        target = turn.state.get("last_appointment_id")
    if not target:
        return clarify("appointment")
    tool = "appointment_history" if history else "get_appointment"
    return Action(tool, {"appointment_id": target})


def availability_question(turn: Turn) -> bool:
    """Constrain obvious read requests even if we cannot parse their dates."""
    text = command_text(turn.message).lower()
    return bool(
        AVAILABILITY_HEAD.match(text)
        or re.match(
            r"(?:(?:am|is|are|do|does|would|will|when|what|where|how|check|can|could|might|should)\b.*\b"
            r"(?:available|availability|free|can meet|be open)\b|(?:can|could|might|should|shall|may) (?:we|i|you) meet\b)",
            text,
        )
    )


def cancel_id(turn: Turn) -> str | None:
    match = re.fullmatch(
        rf"cancel (?:(?:meeting|appointment) )?({MEETING_ID})",
        command_text(turn.message).lower(),
    )
    return match[1] if match else None


def cancel_request(turn: Turn) -> bool:
    return cancel_id(turn) is not None or bool(
        re.fullmatch(
            r"cancel (?:it|(?:that |the )?(?:meeting|appointment))",
            command_text(turn.message).lower(),
        )
    )


def missing_member(turn: Turn) -> bool:
    return command_text(turn.message).lower() in {"add", "remove", "invite"}


def remember_member(turn: Turn, target: str) -> None:
    """Only a single participant correction can continue a membership edit."""
    if member := member_request(turn):
        verb, _, role = member.groups()
        if len(guest_names(member[2])) != 1:
            return
    elif missing_member(turn):
        verb, role = command_text(turn.message).lower(), None
    else:
        return
    turn.clear_draft()
    turn.state["member_draft"] = {
        "id": target,
        "verb": verb,
        "role": role,
        "expires": turn.now.timestamp() + 300,
    }


def resume_member(turn: Turn) -> None:
    draft = turn.state.pop("member_draft", None)
    if not draft:
        return
    name = command_text(turn.message)
    if name_key(name) not in {name_key(n) for n in USERS}:
        return
    if draft["expires"] <= turn.now.timestamp() or draft["id"] != turn.state.get(
        "last_appointment_id"
    ):
        clear_focus(turn.state)
        return
    # The original message stays in private history. Only the planning input is
    # expanded. A bare name never authorizes a write, even in demo mode.
    suffix = f" as {draft['role']}" if draft["role"] else ""
    turn.message = f"{draft['verb']} {name}{suffix}"
    turn.resumed_member = True


def _invited_names(text: str) -> set[str]:
    """Keep unexpected words in an invitation so a partial plan requires clarification."""
    names: set[str] = set()
    for match in re.finditer(r"\b(?:with|invite|inviting)\s+", text):
        clause = re.split(
            r"[.!?;]|,?\s+(?:from|at|on|for|in|today|tomorrow|next|this|if|unless|starting|called|titled|and check|and invite)\b",
            text[match.end() :],
            maxsplit=1,
        )[0]
        names.update(re.split(r"\s*,\s*(?:and\s+)?|\s+and\s+|\s*&\s*", clause.strip()))
    return names


def grounded_users(turn: Turn, slot: SlotRequest | None) -> bool:
    """Reject partial searches and name guesses even if the model returned valid IDs."""
    directory = turn.directory()
    if any(person is None for person in directory.values()):
        return False
    if slot:
        return set(slot.guests) == directory.keys()
    if member := member_request(turn):
        return set(guest_names(member[2])) == directory.keys()
    # Broader language may mention a local participant the planner never
    # looked up. Local names can veto an omission, never supply an ID.
    text = re.sub(r'"[^"]*"', "", name_key(command_text(turn.message)))
    # Unrecognized dates and conditional bookings still require every named
    # participant, including names that may be absent from our directory.
    question = AVAILABILITY_HEAD.match(text)
    if question or BOOK_VERB.match(text):
        requested = _invited_names(text)
        if question:
            requested.update(guest_names(question["person"]))
            requested -= {"i", "me"}
        requested -= {name_key(name) for name, uid in USERS.items() if uid == turn.actor_id}
        if not requested <= directory.keys():
            return False

    def mentioned(name: str) -> bool:
        pattern = r"(?<![\w'-])" + re.escape(name) + r"(?![\w-]|'(?!s\b))"
        return re.search(pattern, text) is not None

    known = {name_key(name) for name, user_id in USERS.items() if user_id != turn.actor_id}
    return all(mentioned(name) for name in directory) and not any(
        mentioned(name) for name in known - directory.keys()
    )


def guest_lookup(turn: Turn) -> Action | None:
    """Try one explicit first name before asking the user to repeat it."""
    if turn.observations:
        return None
    # Only recognize unquoted, standalone invitation clauses. A local match
    # can suggest a search string, never supply an ID or authorize a write.
    text = re.sub(r'"[^"]*"', "", name_key(turn.message))
    names = re.findall(
        rf"\b(?:with|invite) ({NAME})(?=[.?!,]|$| (?:on |at |today\b|tomorrow\b|for |and check\b))",
        text,
    )
    if len(names) == 1:
        for name, user_id in USERS.items():
            if user_id != turn.actor_id and name_key(name) == names[0]:
                return Action("find_users", {"query": name})
    return None


def move_request(turn: Turn) -> re.Match[str] | None:
    """Merge a bare time or a repeated move command with the open clarification."""
    text = command_text(turn.message).lower()
    if text.startswith(("move ", "reschedule ")):
        text = _day_before_clock(text)
    move = MOVE.fullmatch(text)
    draft = turn.state.get("move_draft")
    if not draft:
        return move
    waiting_for_period = turn.state.get("clarification") == "clock_period"
    saved_clock = _clock_text(draft["hour"], draft.get("minute")) if draft["hour"] else None
    if not move:
        if waiting_for_period and saved_clock and text in {"am", "pm"}:
            text = saved_clock + " " + text
        move = MOVE.fullmatch("move it to " + text)
        if not move:
            return None

    # A new explicit date supersedes the draft. Leave an implicit day out of
    # the command so _window uses the meeting's timezone for clock-only moves.
    day = move["day"] or move["date_only"]
    if not day and draft.get("explicit_day"):
        day = draft["day"]
    clock = move.string[move.start("hour") :] if move["hour"] else None
    if not clock and waiting_for_period:
        clock = saved_clock
    return MOVE.fullmatch(" ".join(part for part in ("move it", day, clock) if part))


def remember_move(turn: Turn, move: re.Match[str], result: Data) -> None:
    zone = ZoneInfo(result["timezone"])
    value = move["day"] or move["date_only"]
    original_day = datetime.fromisoformat(result["start_at"]).astimezone(zone).date()
    explicit_day: bool | None = bool(value)
    try:
        day = _day(value, turn.now.date()) if value else original_day
    except ValueError:
        # A malformed date requires a full replacement before accepting a clock.
        day, explicit_day = original_day, None
    draft = turn.state.get("move_draft")
    expires = draft["expires"] if draft else turn.now.timestamp() + 300
    # The clock grammar accepts localized digits. Persist an ASCII minute
    # so the validated draft can be read back for an AM/PM follow-up.
    minute = int(move["minute"]) if move["minute"] else None
    turn.clear_draft()
    turn.state["move_draft"] = {
        "id": result["id"],
        "version": result["version"],
        "day": day.isoformat(),
        "explicit_day": explicit_day,
        "hour": move["hour"],
        "minute": f"{minute:02d}" if minute is not None and minute < 60 else None,
        "expires": expires,
    }


def plan_move(turn: Turn) -> Action | None:
    """Bind a short time clarification to the verified meeting and version."""
    last, result = turn.observations[-1] if turn.observations else (Action(""), {})
    move = move_request(turn)
    if not move:
        turn.state.pop("move_draft", None)
        return None
    draft = turn.state.get("move_draft")
    if draft:
        if (
            turn.now.timestamp() >= draft["expires"]
            or turn.state.get("last_appointment_id", draft["id"]) != draft["id"]
            or turn.state.get("last_appointment_version", draft["version"]) != draft["version"]
        ):
            return clarify("appointment")
        # Legacy drafts also lack a reliable timezone for the saved date.
        if draft.get("explicit_day") is None and not (move["day"] or move["date_only"]):
            clear_focus(turn.state)
            return clarify("date_time")
        select_focus(turn.state, draft["id"], draft["version"])
    if not (appointment := turn.state.get("last_appointment_id")):
        return clarify("appointment")
    ref = {"appointment_id": appointment}
    if last.name != "get_appointment":
        return Action("get_appointment", ref)
    if result["id"] != appointment or (draft and result["version"] != draft["version"]):
        return clarify("appointment")
    changed = _window(move, turn.now, result)
    if isinstance(changed, Action):
        return changed
    return Action("reschedule_appointment", {**ref, **changed})


def future_request(turn: Turn) -> str | None:
    """Distinguish a single next meeting from a paged list of upcoming meetings."""
    match = re.fullmatch(
        r"(?:(?:show|list)(?: me)?|(?:what|when)(?: is|['’]s| are)) (?:my |the )?"
        r"(?:(next) (?:meeting|appointment|call)|(upcoming) (?:meetings|appointments|calls))",
        command_text(turn.message).lower(),
    )
    return (match[1] or match[2]) if match else None


def calendar_request(turn: Turn) -> Action | None:
    """Compute half-open calendar bounds in the conversation's local zone."""
    if future := future_request(turn):
        filters: Data = {"status": "scheduled", "start_at": turn.now.isoformat()}
        if future == "next":
            # The overlap query can return one in-progress meeting before the next one.
            filters["limit"] = 2
        return Action("list_appointments", filters)
    text = command_text(turn.message).lower()
    text = re.sub(
        r"^((?:list|show) (?:me )?)(today|tomorrow)['’]s (meetings|appointments|schedule|calendar|agenda)$",
        r"\1\3 \2",
        text,
    )
    if listing := re.fullmatch(
        r"(?:(?:list|show) (?:me )?(?:my )?|what (?:are my )?|what(?: is|['’]s) (?:on )?my )"
        r"(?:meetings|appointments|schedule|calendar|agenda)"
        r"(?: do i have)?(?: (?:for )?(today|tomorrow|this week|next week))?",
        text,
    ):
        start = turn.now
        args = {"status": "scheduled"}
        if interval := listing[1]:
            start = start.replace(hour=0, minute=0, second=0, microsecond=0)
            if interval.endswith("week"):
                start += timedelta(days=(7 if interval == "next week" else 0) - start.weekday())
            elif interval == "tomorrow":
                start += timedelta(days=1)
            args["end_at"] = (
                start + timedelta(days=7 if interval.endswith("week") else 1)
            ).isoformat()
        return Action("list_appointments", {**args, "start_at": start.isoformat()})
    return None


def matches_member_request(turn: Turn, action: Action) -> bool:
    member = member_request(turn)
    if not member:
        return True
    verb, _, role = member.groups()
    if verb == "remove":
        return action.name == "remove_meeting_member" and not role
    if verb in {"add", "invite"}:
        return action.name == "add_meeting_member" and action.arguments.get("role", "required") == (
            role or "required"
        )
    return action.name == "update_meeting_member" and action.arguments.get("role") == role


def roster_request(turn: Turn) -> bool:
    return bool(
        re.fullmatch(
            r"(?:who(?: is|['’]s) (?:attending|coming|invited)|(?:show|list) (?:the )?(?:members|participants|attendees))"
            r"(?: (?:to |for )?(?:that|this|the) (?:meeting|appointment|call))?",
            command_text(turn.message).lower(),
        )
    )
