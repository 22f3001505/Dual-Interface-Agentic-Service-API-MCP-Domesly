"""Provider-independent actions, turn state and confirmation vocabulary."""

import unicodedata
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Protocol
from uuid import UUID

from mcp.types import Tool

Data = dict[str, Any]
# Reserve room for availability, retries and reconciliation within the tool-call budget.
MAX_NAMED_GUESTS = 4


def is_approval(message: str, pending: Data | None) -> bool:
    """Approval forms shared by the API's proposal binding and the runtime."""
    reply = message.lower().strip().removesuffix(".").removesuffix("!")
    if reply in {"yes", "confirm", "yes please"}:
        return True
    return (
        pending is not None
        and pending.get("name") == "cancel_appointment"
        and reply in {"yes cancel it", "yes, cancel it"}
    )


def is_decline(message: str) -> bool:
    return message.lower().strip().removesuffix(".").removesuffix("!") in {
        "no",
        "decline",
        "no thanks",
        "stop",
        "never mind",
        "nevermind",
    }


def name_key(value: str) -> str:
    return unicodedata.normalize("NFC", value.strip().casefold())


@dataclass(frozen=True)
class Action:
    name: str
    arguments: Data = field(default_factory=dict)


@dataclass
class Turn:
    message: str
    history: list[dict[str, str]]
    state: Data
    now: datetime
    actor_id: UUID
    turn_id: UUID
    observations: list[tuple[Action, Data]] = field(default_factory=list)

    # Turn-local feedback only. Never persist it as a confirmed roster.
    roster_correction: tuple[str, ...] = ()
    resumed_member: bool = False

    def directory(self) -> dict[str, Data | None]:
        """Only an exact, unique, consistent name in a complete page identifies a guest."""
        found: dict[str, Data | None] = {}
        for action, result in self.observations:
            if action.name != "find_users":
                continue
            query = name_key(action.arguments["query"])
            users = result["users"]
            exact = [user for user in users if name_key(user["name"]) == query]
            person = exact[0] if len(exact) == 1 and len(users) < 25 else None
            found[query] = person if found.get(query, person) == person else None
        return found

    def resolved_users(self) -> dict[str, str]:
        return {user["id"]: user["name"] for user in self.directory().values() if user is not None}

    def clear_draft(self) -> None:
        for key in (
            "clarification",
            "booking_draft",
            "move_draft",
            "availability_draft",
            "schedule_expires",
            "member_draft",
        ):
            self.state.pop(key, None)


class Provider(Protocol):
    confirm_writes: bool

    async def choose(self, turn: Turn, tools: dict[str, Tool]) -> Action: ...


class InvalidDecision(Exception):
    """A model response was incomplete or malformed."""


QUESTIONS = {
    "date_time": "Which date and time? For example, tomorrow at 10 AM.",
    "clock_period": "Do you mean AM or PM?",
    "appointment": "Which meeting? List your meetings, then say “show” followed by its ID.",
    "member": "Please provide one unambiguous participant name.",
    "member_change": "Please send one member change at a time. No members were changed.",
    "intent": "I can schedule meetings, check availability and manage members. What would you like to do?",
    "time_zone": "That local time is ambiguous or missing. Please choose another local time.",
}
