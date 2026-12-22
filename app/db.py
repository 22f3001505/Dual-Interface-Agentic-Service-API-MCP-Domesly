"""Bounded process-local pools. Every caller scopes a separate transaction."""

import os
import re
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager, suppress
from typing import Literal
from uuid import UUID

import certifi
from sqlalchemy import URL, event
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine, create_async_engine
from sqlalchemy.pool import QueuePool

from app.capabilities import PROBES, SCHEMA_VERSION
from app.identity import SECRETS
from app.query_guard import SET_ACTOR, guard_read

Role = Literal["reader", "writer", "agent"]
_pools: dict[Role, AsyncEngine] = {}


def database_url(role: str) -> URL:
    if role not in {"admin", "agent", "writer", "reader"}:
        raise ValueError("Unknown database role")
    if host := os.getenv("DOMESLY_NEON_HOST"):
        if not re.fullmatch(r"[a-z0-9.-]+\.neon\.tech", host) or "-pooler." in host:
            raise ValueError("Expected a direct Neon hostname")
        # The deployment receives only the three runtime passwords. Run
        # migrations separately with the owner's local credential file.
        username = os.environ["DOMESLY_MIGRATION_USER"] if role == "admin" else role
        password = None if role == "admin" else os.getenv(f"DOMESLY_{role.upper()}_PASSWORD")
        return URL.create(
            "postgresql+psycopg",
            username=username,
            password=password or (SECRETS / role / "password").read_text().strip(),
            host=host,
            database="domesly",
            query={"sslmode": "verify-full", "sslrootcert": certifi.where()},
        )
    return URL.create(
        "postgresql+psycopg",
        username=role,
        password=(SECRETS / role / "password").read_text().strip(),
        host=os.getenv("PGHOST", "postgres"),
        port=int(os.getenv("PGPORT", "5432")),
        database="domesly",
    )


def engine(role: Role) -> AsyncEngine:
    if role not in _pools:
        hosted = bool(os.getenv("DOMESLY_NEON_HOST"))
        db = create_async_engine(
            database_url(role),
            pool_size=2 if hosted else 5,
            # Two replicas each of API and MCP can share a 24-connection
            # PostgreSQL role. Leave four slots for migrations and probes.
            max_overflow=3 if role == "agent" and not hosted else 0,
            pool_timeout=5,
            pool_pre_ping=True,
            pool_recycle=1200,
            hide_parameters=True,
            isolation_level="REPEATABLE READ" if role == "reader" else "READ COMMITTED",
            connect_args={"connect_timeout": 3, "application_name": f"domesly-{role}"},
        )
        if role == "reader":
            db = db.execution_options(postgresql_readonly=True)
            event.listen(db.sync_engine, "before_cursor_execute", guard_read)
        _pools[role] = db
    return _pools[role]


async def ready(role: Role) -> bool:
    # Invalid host or port settings can fail before a pool is constructed.
    with suppress(SQLAlchemyError, OSError, ValueError):
        async with engine(role).begin() as conn:
            row = await conn.exec_driver_sql(
                PROBES[role], {"role": role, "revision": SCHEMA_VERSION}
            )
            return row.scalar_one() is True
    return False


def pool_usage() -> dict[str, int]:
    """Checked-out connections per initialized pool. No I/O or new pools."""
    return {
        role: pool.pool.checkedout()
        for role, pool in _pools.items()
        if isinstance(pool.pool, QueuePool)
    }


@asynccontextmanager
async def transaction(role: Role, actor: UUID) -> AsyncIterator[AsyncConnection]:
    async with engine(role).begin() as conn:
        await conn.exec_driver_sql(SET_ACTOR, {"actor_id": str(actor)})
        yield conn


async def dispose() -> None:
    while _pools:
        _, pool = _pools.popitem()
        await pool.dispose()
