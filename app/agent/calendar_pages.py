"""One-turn continuation of a calendar listing using the scheduler's cursor."""

from pydantic import Field, ValidationError

from app.agent.focus import clear_focus
from app.agent.intent import command_text
from app.agent.providers import Action, Data, Turn
from app.agent.replies import render
from app.schemas import CalendarCursor, ListAppointments

PAGE_SIZE = 10


class CalendarPage(ListAppointments):
    """Only a bounded, validated continuation can be stored in conversation memory."""

    cursor: CalendarCursor
    limit: int = Field(ge=1, le=PAGE_SIZE, strict=True)


def cap_calendar_page(action: Action) -> Action:
    """Bound the tool call itself so its cursor follows the last displayed row."""
    if action.name != "list_appointments":
        return action
    limit = action.arguments.get("limit", PAGE_SIZE)
    # Preserve small limits and let the usual validators reject malformed inputs.
    if "limit" in action.arguments and (not isinstance(limit, int) or limit <= PAGE_SIZE):
        return action
    return Action(action.name, {**action.arguments, "limit": PAGE_SIZE})


def take_calendar_page(turn: Turn) -> Action | str | None:
    """Consume a saved page once. Any other message expires it before planning."""
    saved = turn.state.pop("calendar_page", None)
    if command_text(turn.message).casefold() not in {"next page", "show more"}:
        return None
    turn.clear_draft()
    clear_focus(turn.state)
    if saved is None:
        return "There’s no next page. Ask me to list your meetings again."
    return Action("list_appointments", saved)


def render_calendar_page(turn: Turn, action: Action, data: Data) -> str:
    """Save only the filters and continuation of a list actually shown to the user."""
    turn.clear_draft()
    turn.state.pop("calendar_page", None)
    text = render(action, data)
    cursor = data.get("next_cursor")
    if not cursor or not data["appointments"]:
        return text
    clear_focus(turn.state)
    args = {k: v for k, v in action.arguments.items() if k != "offset"}
    invalid = text + "\nI couldn’t verify the next page. Please list your meetings again."
    if cursor == args.get("cursor"):
        return invalid
    try:
        page = CalendarPage.model_validate({**args, "cursor": cursor})
    except ValidationError:
        return invalid
    turn.state["calendar_page"] = page.model_dump(mode="json", exclude_unset=True)
    return text + "\nSay “Next page” or “Show more” to see more meetings."
