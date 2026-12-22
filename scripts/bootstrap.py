"""Compose one-shot initialization. Only the operator container holds the signing key."""

import argparse
import os
import secrets
from datetime import UTC, datetime, timedelta
from pathlib import Path

import jwt
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat

from app.identity import (
    ACCOUNTS,
    AUDIENCE,
    GENERATIONS,
    ISSUER,
    MAX_TOKEN_SECONDS,
    SAMPLES,
    SECRETS,
    USERS,
)

PRIVATE = SECRETS / "private/signing"
PUBLIC = SECRETS / "public/verification.pem"


def save(path: Path, content: bytes, mode: int) -> None:
    path.parent.mkdir(exist_ok=True, parents=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_bytes(content)
    tmp.chmod(mode)
    tmp.replace(path)


def initialize() -> None:
    os.umask(0o077)
    if not PRIVATE.exists():
        save(PRIVATE, Ed25519PrivateKey.generate().private_bytes_raw(), 0o400)
    key = Ed25519PrivateKey.from_private_bytes(PRIVATE.read_bytes())
    save(
        PUBLIC,
        key.public_key().public_bytes(Encoding.PEM, PublicFormat.SubjectPublicKeyInfo),
        0o444,
    )
    # Each mount is private to the containers needing that credential.
    for role in ("admin", "writer", "reader", "agent"):
        path = SECRETS / role / "password"
        if not path.exists():
            save(path, secrets.token_urlsafe(36).encode(), 0o444)


def token(name: str, ttl: int = MAX_TOKEN_SECONDS) -> str:
    if type(ttl) is not int or not 1 <= ttl <= MAX_TOKEN_SECONDS:
        raise ValueError("Token lifetime must be between 1 and 3600 seconds")
    now = datetime.now(UTC)
    return jwt.encode(
        {
            "sub": str(USERS[name]),
            "iat": now,
            "generation": GENERATIONS[USERS[name]],
            "exp": now + timedelta(seconds=ttl),
            "iss": ISSUER,
            "aud": AUDIENCE,
        },
        Ed25519PrivateKey.from_private_bytes(PRIVATE.read_bytes()),
        algorithm="EdDSA",
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("command", choices=["init", "token"])
    parser.add_argument("name", nargs="?", choices=list(USERS))
    parser.add_argument("--ttl", type=int, default=MAX_TOKEN_SECONDS)
    args = parser.parse_args()
    if args.command == "init":
        initialize()
    else:
        if not args.name and ACCOUNTS is not SAMPLES:
            parser.error("Specify the account name for this workspace.")
        if not 1 <= args.ttl <= MAX_TOKEN_SECONDS:
            parser.error(f"Token lifetime must be between 1 and {MAX_TOKEN_SECONDS} seconds.")
        print(token(args.name or "Alice", args.ttl))
