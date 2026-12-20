"""Preview or apply one operator-selected batch of business record retention."""

import argparse
import json
from datetime import datetime, timedelta

from sqlalchemy import Connection, create_engine, delete, func, null, select, update
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.pool import NullPool

from app.capabilities import SCHEMA_VERSION
from app.db import database_url
from app.tables import audit_events, operations


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--days", required=True, type=int, help="Keep at least this many days")
    parser.add_argument("--batch-size", required=True, type=int, help="Maximum rows per table")
    parser.add_argument(
        "--apply",
        action="store_true",
        help="Delete old audit entries (including history) and erase old operation snapshots",
    )
    args = parser.parse_args(argv)
    if not 1 <= args.days <= 36_500:
        parser.error("--days must be between 1 and 36500")
    if not 1 <= args.batch_size <= 10_000:
        parser.error("--batch-size must be between 1 and 10000")
    return args


def batch(conn: Connection, cutoff: datetime, size: int, *, apply: bool) -> tuple[int, int]:
    a, o = audit_events.c, operations.c
    events = select(a.id).where(a.created_at < cutoff).order_by(a.created_at, a.id).limit(size)
    snapshots = (
        select(o.actor_id, o.operation_id)
        .where(o.created_at < cutoff, o.result.is_not(None))
        .order_by(o.created_at, o.actor_id, o.operation_id)
        .limit(size)
    )
    if not apply:
        return (
            conn.execute(select(func.count()).select_from(events.subquery())).scalar_one(),
            conn.execute(select(func.count()).select_from(snapshots.subquery())).scalar_one(),
        )

    # Competing maintenance passes skip rows locked by another worker. Keep
    # the actor-scoped operation key and fingerprint to block duplicate writes.
    old = events.with_for_update(skip_locked=True).cte()
    expired = snapshots.with_for_update(skip_locked=True).cte()
    deleted = conn.execute(delete(audit_events).where(a.id == old.c.id))
    redacted = conn.execute(
        update(operations)
        .where(o.actor_id == expired.c.actor_id, o.operation_id == expired.c.operation_id)
        .values(result=null())
    )
    return deleted.rowcount, redacted.rowcount


def main() -> None:
    args = parse_args()
    try:
        engine = create_engine(
            database_url("admin"),
            poolclass=NullPool,
            hide_parameters=True,
            connect_args={"connect_timeout": 5},
            execution_options={"postgresql_readonly": not args.apply},
        )
        with engine.begin() as conn:
            conn.exec_driver_sql("SET LOCAL statement_timeout = '15s'")
            conn.exec_driver_sql("SET LOCAL lock_timeout = '2s'")
            version = conn.exec_driver_sql("SELECT version_num FROM alembic_version").scalar_one()
            if version != SCHEMA_VERSION:
                raise SystemExit("Database revision mismatch. Check migrations before retention.")
            now: datetime = conn.execute(select(func.transaction_timestamp())).scalar_one()
            cutoff = now - timedelta(days=args.days)
            events, snapshots = batch(conn, cutoff, args.batch_size, apply=args.apply)
    except (OSError, SQLAlchemyError):
        raise SystemExit(
            "Retention failed. Check the migration credentials and database."
        ) from None
    print(
        json.dumps(
            {
                "mode": "applied" if args.apply else "dry-run",
                "cutoff": cutoff.isoformat(),
                "batch_size": args.batch_size,
                "audit_rows": events,
                "operation_snapshots": snapshots,
            }
        )
    )


if __name__ == "__main__":
    main()
