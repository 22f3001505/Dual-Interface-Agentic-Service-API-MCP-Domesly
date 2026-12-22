"""One operator-managed workspace per deployment, with a synthetic default."""

import json
import os
from pathlib import Path
from uuid import NAMESPACE_URL, UUID, uuid5

from pydantic import BaseModel, ConfigDict, Field, TypeAdapter

from app.json_fields import unique_fields
from app.schemas import DIRECTORY_LIMIT, Timezone

SECRETS = Path(os.getenv("DOMESLY_SECRETS", "/run/domesly"))
ISSUER = "domesly-local"
AUDIENCE = "domesly"
MAX_TOKEN_SECONDS = 3600


class Account(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    id: UUID
    name: str = Field(pattern=r"^[A-Za-z][A-Za-z'-]{0,50}$")
    timezone: Timezone
    generation: int = Field(strict=True, ge=1, le=2**31 - 1)


SAMPLES = tuple(
    Account(
        id=uuid5(NAMESPACE_URL, f"urn:domesly:{name}"),
        name=name,
        timezone="Asia/Kolkata",
        generation=1,
    )
    for name in ("Alice", "Rahul", "Priya", "Sam")
)


def directory(raw: str | None) -> tuple[Account, ...]:
    if raw is None or raw == "":
        return SAMPLES
    try:
        entries = json.loads(raw, object_pairs_hook=unique_fields)
        accounts = TypeAdapter(tuple[Account, ...]).validate_python(entries)
    except (ValueError, RecursionError):
        # Do not print operator-supplied account details on startup errors.
        raise ValueError("Invalid DOMESLY_ACCOUNTS entry") from None
    if not 1 <= len(accounts) <= DIRECTORY_LIMIT:
        raise ValueError(f"Expected one to {DIRECTORY_LIMIT} workspace accounts")
    if len({a.id for a in accounts}) != len(accounts) or len(
        {a.name.casefold() for a in accounts}
    ) != len(accounts):
        raise ValueError("Account IDs and names must be unique")
    if any(a.id.version != 4 for a in accounts):
        raise ValueError("Use a new UUIDv4 per account, never a demo identity")
    return accounts


ACCOUNTS = directory(os.getenv("DOMESLY_ACCOUNTS"))
USERS = {a.name: a.id for a in ACCOUNTS}
GENERATIONS = {a.id: a.generation for a in ACCOUNTS}
