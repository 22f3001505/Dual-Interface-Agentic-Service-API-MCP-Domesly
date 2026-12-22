"""Verify a read-only Neon snapshot in a fresh, network-isolated PostgreSQL container."""

import argparse
import os
import subprocess
import tempfile
import time
from collections.abc import Iterator
from contextlib import contextmanager
from uuid import uuid4

import psycopg

from app.capabilities import PROBES, SCHEMA_VERSION
from app.db import database_url

IMAGE = "postgres:18-alpine@sha256:8b91ad9fee480dd9c050dd82285299bd6922db2a7cf19afb00fdb936ec561ce5"
# Compare rows in one exported snapshot so concurrent bookings cannot invalidate the drill.
# The dump stays in an unnamed local file until it is passed to pg_restore via stdin.
CHECK = """
SELECT (SELECT version_num FROM public.alembic_version),
       (SELECT count(*) FROM public.users),
       (SELECT count(*) FROM public.appointments),
       (SELECT count(*) FROM public.appointment_members),
       (SELECT count(*) FROM public.participant_slots),
       (SELECT count(*) FROM public.operations),
       (SELECT count(*) FROM public.audit_events),
       (SELECT count(*) FROM public.conversations),
       (SELECT count(*) FROM public.turns),
       (SELECT count(*) FROM public.tool_runs),
       (SELECT count(*) FROM public.request_budgets),
       has_table_privilege('reader','public.appointments','SELECT')::int,
       has_table_privilege('reader','public.appointments','UPDATE')::int,
       has_table_privilege('agent','public.appointments','SELECT')::int,
       (SELECT count(*) FROM pg_catalog.pg_policies WHERE schemaname='public')
"""
# pg_dump excludes cluster-level roles and their connection defaults. The two Neon
# identities only need to exist as grant targets for the restored default ACLs.
LOCAL_ROLES = """
CREATE ROLE cloud_admin NOLOGIN;
CREATE ROLE neon_superuser NOLOGIN;
CREATE ROLE reader LOGIN;
CREATE ROLE writer LOGIN;
CREATE ROLE agent LOGIN;
ALTER ROLE reader SET default_transaction_read_only = on;
REVOKE ALL ON DATABASE domesly FROM PUBLIC;
GRANT CONNECT ON DATABASE domesly TO reader, writer, agent;
"""


def docker(*args: str, stdin: int | None = None) -> str:
    result = subprocess.run(
        ["docker", *args],
        stdin=stdin,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        timeout=120,
        check=True,
    )
    return result.stdout.decode().strip()


@contextmanager
def isolated_database() -> Iterator[str]:
    # No port, network, volume mount or host credential is granted to the target.
    name = "domesly-restore-" + uuid4().hex
    container = docker(
        "run",
        "-d",
        "--rm",
        "--network",
        "none",
        "--name",
        name,
        "-e",
        "POSTGRES_HOST_AUTH_METHOD=trust",
        "-e",
        "POSTGRES_DB=domesly",
        IMAGE,
    )
    try:
        for _ in range(80):
            try:
                docker("exec", container, "pg_isready", "-h", "127.0.0.1", "-U", "postgres")
                break
            except subprocess.CalledProcessError:
                time.sleep(0.5)
        else:
            raise RuntimeError("Isolated database did not start")
        yield container
    finally:
        docker("rm", "-fv", container)


def verify(pg_dump: str) -> None:
    if not os.getenv("DOMESLY_NEON_HOST"):
        raise ValueError("Set the direct Neon host and operator credentials")
    url = database_url("admin")
    if not url.host or not url.password or not url.username or not url.database:
        raise ValueError("Missing operator settings")
    root_cert = str(url.query["sslrootcert"])
    with isolated_database() as container, tempfile.TemporaryFile() as dump:
        # Keep the dump in an unnamed, private file. Never put credentials in command arguments.
        with psycopg.connect(
            host=url.host,
            user=url.username,
            dbname=url.database,
            password=url.password,
            sslmode="verify-full",
            sslrootcert=root_cert,
            connect_timeout=12,
            options="-c default_transaction_read_only=on",
        ) as source:
            source.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
            snapshot = source.execute("SELECT pg_export_snapshot()").fetchone()
            expected = source.execute(CHECK).fetchone()
            if (
                not snapshot
                or not expected
                or expected[0] != SCHEMA_VERSION
                or expected[-4:-1] != (1, 0, 0)
                or not expected[-1]
            ):
                raise RuntimeError("Unexpected source schema or access grants")
            env = dict(
                PATH=os.environ["PATH"],
                PGHOST=url.host,
                PGDATABASE=url.database,
                PGUSER=url.username,
                PGPASSWORD=url.password,
                PGSSLMODE="verify-full",
                PGSSLROOTCERT=root_cert,
                PGCONNECT_TIMEOUT="12",
                PGOPTIONS="-c default_transaction_read_only=on",
            )
            subprocess.run(
                [
                    pg_dump,
                    "-Fc",
                    "--no-password",
                    "--lock-wait-timeout=5s",
                    "--snapshot",
                    snapshot[0],
                ],
                env=env,
                stdout=dump,
                stderr=subprocess.DEVNULL,
                timeout=120,
                check=True,
            )
        dump.seek(0)
        psql = (
            "exec",
            container,
            "psql",
            "-XAtq",
            "-v",
            "ON_ERROR_STOP=1",
            "-d",
            "domesly",
            "-U",
        )
        docker(*psql, "postgres", "-c", LOCAL_ROLES)
        docker(
            "exec",
            "-i",
            container,
            "pg_restore",
            "-U",
            "postgres",
            "--no-owner",
            "--single-transaction",
            "--exit-on-error",
            "-d",
            "domesly",
            stdin=dump.fileno(),
        )
        actual = docker(*psql, "postgres", "-c", CHECK)
        if actual != "|".join(map(str, expected)):
            raise RuntimeError("Restored counts, schema, access grants or policy count differ")
        for role, probe in PROBES.items():
            # Both identifiers are fixed application constants, never operator input.
            statement = probe % {"role": f"'{role}'", "revision": f"'{SCHEMA_VERSION}'"}
            if docker(*psql, role, "-c", statement) != "t":
                raise RuntimeError(f"Restored {role} readiness probe failed")
    print(
        "PASS  Hosted snapshot restored locally. Schema, 10 table counts, grants and policy "
        "count match. All three runtime readiness probes passed."
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--pg-dump", default="pg_dump", help="PostgreSQL 18 pg_dump executable")
    try:
        verify(parser.parse_args().pg_dump)
    except (psycopg.Error, subprocess.SubprocessError, OSError) as exc:
        raise SystemExit(
            f"Restore drill failed ({type(exc).__name__}). Check Docker, operator access and pg_dump version."
        ) from None
