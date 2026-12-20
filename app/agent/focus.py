"""Keep the selected appointment and the version shown to the user together."""

from app.agent.providers import Data


def clear_focus(state: Data) -> None:
    state.pop("last_appointment_id", None)
    state.pop("last_appointment_version", None)


def select_focus(state: Data, appointment_id: str, version: int | None = None) -> None:
    # A roster or history has no full snapshot. It can keep an existing
    # version for the same meeting, but must never inherit another's.
    if state.get("last_appointment_id") != appointment_id:
        clear_focus(state)
    state["last_appointment_id"] = appointment_id
    if version is not None:
        state["last_appointment_version"] = version


def selected_version(state: Data, appointment_id: str) -> int | None:
    if state.get("last_appointment_id") != appointment_id:
        return None
    return state.get("last_appointment_version")
