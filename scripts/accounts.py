"""Migrate the database and register explicitly configured identities as the operator."""

from collections.abc import Sequence

from alembic import command
from alembic.config import Config
from sqlalchemy import Connection, create_engine, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.pool import NullPool

from app.db import database_url
from app.identity import ACCOUNTS, SAMPLES, Account
from app.tables import users


def provision(conn: Connection, accounts: Sequence[Account]) -> None:
    """Allow timezone changes. Never reassign existing appointments by renaming an ID."""
    for account in accounts:
        stmt = insert(users).values(id=account.id, name=account.name, timezone=account.timezone)
        conn.execute(stmt.on_conflict_do_nothing(index_elements=[users.c.id]))
        name, timezone = conn.execute(
            select(users.c.name, users.c.timezone).where(users.c.id == account.id).with_for_update()
        ).one()
        if name != account.name:
            raise ValueError("A workspace ID already belongs to another name")
        if timezone != account.timezone:
            conn.execute(
                users.update().where(users.c.id == account.id).values(timezone=account.timezone)
            )


def main() -> None:
    command.upgrade(Config("alembic.ini"), "head")
    if ACCOUNTS is SAMPLES:
        return
    engine = create_engine(database_url("admin"), poolclass=NullPool, hide_parameters=True)
    with engine.begin() as conn:
        provision(conn, sorted(ACCOUNTS, key=lambda account: account.id))


if __name__ == "__main__":
    main()
