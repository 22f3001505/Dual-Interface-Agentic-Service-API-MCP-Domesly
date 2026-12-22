"""Hosted credentials must preserve the same runtime roles as Compose."""

import certifi
import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat

from app import auth, db, quota

HOST = "ep-example.us-east-1.aws.neon.tech"


def test_hosted_admission_allows_for_a_cold_connection(monkeypatch):
    monkeypatch.delenv("DOMESLY_NEON_HOST", raising=False)
    assert quota.admission_timeout() == 0.5
    monkeypatch.setenv("DOMESLY_NEON_HOST", HOST)
    assert quota.admission_timeout() == 5


@pytest.mark.parametrize("role", ["writer", "reader", "agent"])
def test_hosted_database_uses_only_requested_role_and_verifies_tls(monkeypatch, role):
    monkeypatch.setenv("DOMESLY_NEON_HOST", HOST)
    monkeypatch.setenv(f"DOMESLY_{role.upper()}_PASSWORD", "private:password#")
    monkeypatch.setenv("DATABASE_URL", "postgres://owner@unused/other")
    url = db.database_url(role)
    assert (url.host, url.database, url.username) == (HOST, "domesly", role)
    assert url.password == "private:password#"
    assert f"://{role}:***@{HOST}/" in str(url)
    assert url.query == {"sslmode": "verify-full", "sslrootcert": certifi.where()}
    monkeypatch.delenv("DOMESLY_MIGRATION_USER", raising=False)
    with pytest.raises(KeyError):
        db.database_url("admin")


@pytest.mark.parametrize("host", ["ep-pooler.us.neon.tech", "localhost", "db.neon.tech.example"])
def test_hosted_database_refuses_unexpected_hosts(monkeypatch, host):
    monkeypatch.setenv("DOMESLY_NEON_HOST", host)
    with pytest.raises(ValueError):
        db.database_url("reader")


async def test_unusable_database_configuration_is_not_ready(monkeypatch):
    monkeypatch.setattr(db, "_pools", {})
    monkeypatch.setenv("DOMESLY_NEON_HOST", "invalid.example")
    assert not await db.ready("reader")


def test_hosted_verifier_only_needs_public_material(monkeypatch):
    public = Ed25519PrivateKey.generate().public_key()
    pem = public.public_bytes(Encoding.PEM, PublicFormat.SubjectPublicKeyInfo)
    monkeypatch.setenv("DOMESLY_VERIFY_PEM", pem.decode().strip())
    auth.verification_key.cache_clear()
    try:
        assert auth.verification_key().public_bytes_raw() == public.public_bytes_raw()
    finally:
        auth.verification_key.cache_clear()
