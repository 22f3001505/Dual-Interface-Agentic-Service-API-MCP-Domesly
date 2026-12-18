"""Only the one-shot migration job receives admin credentials."""

from alembic import context
from sqlalchemy import create_engine
from sqlalchemy.pool import NullPool

from app.db import database_url

engine = create_engine(database_url("admin"), poolclass=NullPool, hide_parameters=True)
with engine.begin() as conn:
    context.configure(connection=conn)
    with context.begin_transaction():
        context.run_migrations()
