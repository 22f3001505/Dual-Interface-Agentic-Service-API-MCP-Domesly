"""Account configuration, provisioning, directory isolation and token revocation."""

import json
from pathlib import Path
from unittest.mock import AsyncMock
from uuid import uuid4

import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from sqlalchemy import create_engine, select
from starlette.datastructures import Headers

from app import auth, repository
from app.identity import AUDIENCE, MAX_TOKEN_SECONDS, SAMPLES, Account, directory
from app.schemas import DIRECTORY_LIMIT
from app.tables import users
from scripts import bootstrap
from scripts.accounts import provision


def account(name: str = "Jules") -> Account:
    return Account(id=uuid4(), name=name, timezone="UTC", generation=1)


def test_directory_requires_unique_stable_ids_and_unambiguous_names() -> None:
    assert directory(None) is directory("") is SAMPLES
    first = account().model_dump(mode="json")
    second = account("Lee").model_dump(mode="json")
    assert directory(json.dumps([first, second])) == (Account(**first), Account(**second))
    for invalid in [
        [],
        [first, dict(second, name="JULES")],
        [first, dict(second, id=first["id"])],
        [SAMPLES[0].model_dump(mode="json")],
        [dict(first, generation=True)],
        [dict(first, generation=0)],
        [dict(first, timezone="Unknown/Zone")],
        [dict(first, name="Jules or Lee")],
        [dict(first, unrecognized=True)],
        [first] * (DIRECTORY_LIMIT + 1),
    ]:
        with pytest.raises(ValueError) as problem:
            directory(json.dumps(invalid))
        assert first["id"] not in str(problem.value)
    duplicate = json.dumps([first]).replace('"generation": 1', '"generation": 1, "generation": 2')
    for malformed in (duplicate, "null", "{"):
        with pytest.raises(ValueError, match="Invalid DOMESLY_ACCOUNTS"):
            directory(malformed)


def test_managed_tokens_require_exact_generation_and_short_lifetime(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    person = account()
    key = Ed25519PrivateKey.generate()
    private = tmp_path / "signing"
    private.write_bytes(key.private_bytes_raw())
    monkeypatch.setattr(bootstrap, "PRIVATE", private)
    monkeypatch.setattr(bootstrap, "USERS", {person.name: person.id})
    monkeypatch.setattr(bootstrap, "GENERATIONS", {person.id: person.generation})
    monkeypatch.setattr(auth, "verification_key", key.public_key)
    monkeypatch.setattr(auth, "GENERATIONS", {person.id: person.generation})

    def bearer(token: str) -> Headers:
        return Headers({"Authorization": f"Bearer {token}"})

    token = bootstrap.token(person.name, 300)
    assert auth.authenticate(bearer(token)) == (person.id, token)
    claims = jwt.decode(token, key.public_key(), algorithms=["EdDSA"], audience=AUDIENCE)
    assert claims["exp"] - claims["iat"] == 300
    assert claims.pop("generation") == 1
    for invalid in [
        claims,
        dict(claims, generation=True),
        dict(claims, generation="1"),
        dict(claims, generation=1, iat=str(claims["iat"])),
        dict(claims, generation=1, exp=claims["iat"] + MAX_TOKEN_SECONDS + 1),
    ]:
        with pytest.raises(ValueError):
            auth.authenticate(bearer(jwt.encode(invalid, key, algorithm="EdDSA")))
    for ttl in (0, MAX_TOKEN_SECONDS + 1):
        with pytest.raises(ValueError):
            bootstrap.token(person.name, ttl)

    monkeypatch.setitem(auth.GENERATIONS, person.id, 2)
    with pytest.raises(ValueError):
        auth.authenticate(bearer(token))
    monkeypatch.setitem(bootstrap.GENERATIONS, person.id, 2)
    fresh = bootstrap.token(person.name)
    assert auth.authenticate(bearer(fresh))[0] == person.id
    monkeypatch.delitem(auth.GENERATIONS, person.id)
    with pytest.raises(ValueError):
        auth.authenticate(bearer(fresh))


async def test_directory_change_preserves_rows_but_limits_lookup_and_invites(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Execute the Core statements in memory, including the idempotent ON CONFLICT.
    engine = create_engine("sqlite://")
    users.create(engine)
    retired, current = account("Lee"), account()
    updated = current.model_copy(update={"timezone": "Europe/Paris"})
    with engine.begin() as conn:
        provision(conn, (retired, current))
        provision(conn, (updated,))
        provision(conn, (updated,))
    with pytest.raises(ValueError, match="another name"), engine.begin() as conn:
        provision(conn, (account("Alex"), current.model_copy(update={"name": "Morgan"})))

    monkeypatch.setattr(repository, "USERS", {current.name: current.id})
    with engine.connect() as conn:
        assert set(conn.scalars(select(users.c.id))) == {retired.id, current.id}
        reader = AsyncMock()
        reader.execute.side_effect = conn.execute
        assert not await repository.known_users(reader, {retired.id, current.id})
        reader.execute.assert_not_awaited()
        assert await repository.known_users(reader, {current.id})
        assert (await repository.find_users(reader, retired.name)).users == []
        workspace = await repository.workspace(reader, current.id)
        assert workspace.users == [workspace.me]
        assert workspace.me.timezone == updated.timezone
    engine.dispose()
