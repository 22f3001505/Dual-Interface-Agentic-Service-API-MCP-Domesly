"""Local directory and token settings for the self-contained assessment deployment."""

import os
from pathlib import Path
from uuid import NAMESPACE_URL, uuid5

SECRETS = Path(os.getenv("DOMESLY_SECRETS", "/run/domesly"))
ISSUER = "domesly-local"
AUDIENCE = "domesly"
USERS = {
    name: uuid5(NAMESPACE_URL, f"urn:domesly:{name}") for name in ("Alice", "Rahul", "Priya", "Sam")
}
