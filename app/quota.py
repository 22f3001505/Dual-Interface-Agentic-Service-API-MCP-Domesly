"""Admit requests with one bounded sliding window per actor and service."""

import asyncio
import os
from uuid import UUID

from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.exc import TimeoutError as PoolTimeout

from app import db

# The unique key serializes admissions across workers. Once the window fills,
# replace the oldest sample only when it has expired. PostgreSQL evaluates
# the conflict update after locking the row. A rejected request writes no hit.
ADMIT = """
    INSERT INTO request_budgets AS b (actor_id, service, hits)
    VALUES (%(actor)s, %(service)s, ARRAY[clock_timestamp()])
    ON CONFLICT (actor_id, service) DO UPDATE SET hits =
        CASE WHEN b.hits[cardinality(b.hits)] <= clock_timestamp() - interval '1 minute'
            THEN ARRAY[clock_timestamp()]
            ELSE array_append(b.hits[greatest(1, cardinality(b.hits) - %(cap)s + 2):],
                              clock_timestamp())
        END
    WHERE cardinality(b.hits) < %(cap)s
        OR b.hits[1] <= clock_timestamp() - interval '1 minute'
    RETURNING true
"""


def capacity(service: str) -> int:
    return 60 if service == "agent" else 600


def admission_timeout() -> float:
    # A hosted connection may need to wake suspended PostgreSQL compute.
    # Keep the tighter deadline for the always-on Compose network.
    return 5.0 if os.getenv("DOMESLY_NEON_HOST") else 0.5


async def admit(service: str, actor: UUID) -> bool | None:
    """None delegates to the per-process emergency limit during database failures."""
    try:
        async with (
            asyncio.timeout(admission_timeout()),
            db.transaction("agent" if service == "agent" else "writer", actor) as conn,
        ):
            result = await conn.exec_driver_sql(
                ADMIT, {"actor": actor, "service": service, "cap": capacity(service)}
            )
            return result.scalar_one_or_none() is True
    except (TimeoutError, PoolTimeout):
        # A slow or saturated shared counter may still have charged this
        # request. Let the HTTP boundary return 503 before dispatch.
        raise
    except (SQLAlchemyError, OSError):
        return None
