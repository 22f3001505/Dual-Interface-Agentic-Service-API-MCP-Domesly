"""Bounded process-local pools. Every caller scopes a separate transaction."""

import os
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager, suppress
from typing import Literal
from uuid import UUID

from sqlalchemy import URL, column, event, select, table
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine, create_async_engine

from app.identity import SECRETS
from app.query_guard import SET_ACTOR, guard_read

Role = Literal["reader", "writer", "agent"]
_pools: dict[Role, AsyncEngine] = {}


def database_url(role: str) -> URL:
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
        db = create_async_engine(
            database_url(role),
            pool_size=5,
            max_overflow=3,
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
    source = table("conversations" if role == "agent" else "users", column("id"))
    with suppress(SQLAlchemyError, OSError):
        async with engine(role).begin() as conn:
            await conn.execute(select(source.c.id).limit(1))
        return True
    return False


@asynccontextmanager
async def transaction(role: Role, actor: UUID) -> AsyncIterator[AsyncConnection]:
    async with engine(role).begin() as conn:
        await conn.exec_driver_sql(SET_ACTOR, {"actor_id": str(actor)})
        yield conn


async def dispose() -> None:
    while _pools:
        _, pool = _pools.popitem()
        await pool.dispose()
