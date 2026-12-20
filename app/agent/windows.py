"""Bind an explicit, offset-aware scheduling interval before model planning."""

import re
from datetime import datetime

from pydantic import ValidationError

from app.schemas import TimeWindow

# Accept only two complete, connected timestamps outside double-quoted titles.
_INSTANT = r"\b\d{4}-\d\d-\d\dT\d\d:\d\d(?::\d\d(?:\.\d{1,6})?)?(?:Z|[+-]\d\d:\d\d)\b"
_RANGE = re.compile(
    rf"({_INSTANT})(?:\s+(?:to|until|through|and end(?:ing)?(?: at)?)\s+|\s*[–—/]\s*)({_INSTANT})",
    re.IGNORECASE,
)
_ZONE = re.compile(r"\b(?:UTC|[A-Za-z_]+(?:/[A-Za-z0-9_+-]+)+)\b")


def explicit_window(message: str, now: datetime) -> dict[str, str] | None:
    """Only bind authoritative timestamps. Leave ambiguous language to the planner."""
    text = re.sub(r'"[^"]*"', "", message)
    match = _RANGE.search(text)
    if not match or len(re.findall(_INSTANT, text, re.I)) != 2:
        return None
    zones = set(_ZONE.findall(text))
    if len(zones) > 1:
        return None
    zone = next(iter(zones), str(now.tzinfo))
    try:
        window = TimeWindow.model_validate(
            {"start_at": match[1], "end_at": match[2], "timezone": zone}
        )
    except ValidationError:
        return None
    return window.model_dump(mode="json")
