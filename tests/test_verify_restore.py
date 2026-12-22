"""Offline checks of the operator-only hosted restore drill."""

import subprocess
from unittest.mock import MagicMock, Mock, call

import psycopg
import pytest
from sqlalchemy import URL

from app.capabilities import SCHEMA_VERSION
from scripts import verify_restore as drill


@pytest.mark.parametrize("host", ["", "test-pooler.neon.tech", "example.org"])
def test_restore_requires_a_direct_neon_host(host: str, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DOMESLY_NEON_HOST", host)
    with pytest.raises(ValueError, match="direct Neon"):
        drill.verify("pg_dump")


@pytest.mark.parametrize("failure", [None, "counts", "reader"])
def test_snapshot_is_read_only_and_cleanup_is_unconditional(
    failure: str | None, monkeypatch: pytest.MonkeyPatch
) -> None:
    url = URL.create(
        "postgresql",
        host="test.neon.tech",
        database="domesly",
        username="operator",
        password="synthetic-password",
        query={"sslrootcert": "test.crt"},
    )
    monkeypatch.setenv("DOMESLY_NEON_HOST", "test.neon.tech")
    monkeypatch.setattr(drill, "database_url", Mock(return_value=url))
    connect = MagicMock()
    source = connect.return_value.__enter__.return_value
    counts = (SCHEMA_VERSION, *range(10), 1, 0, 0, 24)
    source.execute.return_value.fetchone.side_effect = [("fixed-snapshot",), counts]
    monkeypatch.setattr(psycopg, "connect", connect)
    dump = Mock()
    monkeypatch.setattr(subprocess, "run", dump)

    def target(*args: str, stdin: int | None = None) -> str:
        if args[0] == "run":
            assert args[args.index("--network") + 1] == "none"
            assert "--rm" in args
            return "local-target"
        if "pg_restore" in args:
            assert stdin is not None and "--single-transaction" in args
        if args[-1] == drill.CHECK:
            return "" if failure == "counts" else "|".join(map(str, counts))
        return "f" if failure == "reader" and "reader" in args else "t"

    docker = Mock(side_effect=target)
    monkeypatch.setattr(drill, "docker", docker)
    if failure:
        with pytest.raises(RuntimeError, match=failure):
            drill.verify("pg_dump")
    else:
        drill.verify("pg_dump")

    assert "default_transaction_read_only=on" in connect.call_args.kwargs["options"]
    assert "READ ONLY" in source.execute.call_args_list[0].args[0]
    args = dump.call_args.args[0]
    assert args[args.index("--snapshot") + 1] == "fixed-snapshot"
    assert "default_transaction_read_only=on" in dump.call_args.kwargs["env"]["PGOPTIONS"]
    assert "synthetic-password" not in str(args) + str(docker.call_args_list)
    assert docker.call_args == call("rm", "-fv", "local-target")
