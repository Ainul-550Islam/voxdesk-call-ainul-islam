#!/usr/bin/env python3
"""One bounded, tenant/environment-scoped Lead phone backfill batch.

Dry-run is the default. Explicit --commit writes at most 5,000 compare-and-set
updates in a single transaction. It never changes DNC evaluation or certifies
cutover. RLS must be configured for the actual database role; this tool cannot
prove visibility of every tenant or catch direct SQL writers after the scan.
The deployment owner must handle concurrent dual-write, invalid values,
repeated verification, migration locks, backup and rollback separately.
"""
from __future__ import annotations

import argparse
from dataclasses import asdict, dataclass
import json
import os
import re
import uuid
from typing import Callable

import sqlalchemy as sa
from sqlalchemy.engine import Connection

from app.telephony.lead_phone_index import indexed_phone


LEADS = sa.table(
    "leads", sa.column("id", sa.Uuid()), sa.column("tenant_id", sa.Uuid()),
    sa.column("environment_id", sa.Uuid()), sa.column("phone", sa.String(32)),
    sa.column("phone_e164", sa.String(32)),
)


@dataclass(frozen=True)
class BatchReport:
    scanned: int
    changed: int
    invalid: int
    conflicts: int
    last_id: str | None
    dry_run: bool


def backfill_batch(connection: Connection, *, tenant_id: uuid.UUID, environment_id: uuid.UUID,
                   after: uuid.UUID | None = None, limit: int = 5000, dry_run: bool = True,
                   normalizer: Callable[[str | None], str | None] = indexed_phone) -> BatchReport:
    """Process one keyset page; caller controls transaction and commit/rollback.

    Compare both phone and previous derived value on update. A missed concurrent
    change increments conflicts; callers must rerun from the beginning later.
    Do not log rows, raw numbers, URL or exception messages from this tool.
    """
    if not isinstance(tenant_id, uuid.UUID) or not isinstance(environment_id, uuid.UUID):
        raise ValueError("tenant and environment UUIDs are required")
    if after is not None and not isinstance(after, uuid.UUID):
        raise ValueError("after must be a UUID")
    if type(limit) is not int or not 1 <= limit <= 5000 or type(dry_run) is not bool or not callable(normalizer):
        raise ValueError("invalid limit, dry-run flag or normalizer")
    statement = sa.select(LEADS.c.id, LEADS.c.phone, LEADS.c.phone_e164).where(
        LEADS.c.tenant_id == tenant_id, LEADS.c.environment_id == environment_id,
    )
    if after is not None:
        statement = statement.where(LEADS.c.id > after)
    rows = connection.execute(statement.order_by(LEADS.c.id).limit(limit)).all()
    changed = invalid = conflicts = 0
    for row in rows:
        normalized = normalizer(row.phone)
        if normalized is not None and (not isinstance(normalized, str) or re.fullmatch(r"\+[1-9][0-9]{7,14}", normalized, flags=re.ASCII) is None):
            raise ValueError("invalid normalizer result")
        if normalized is None:
            invalid += 1
        if normalized == row.phone_e164:
            continue
        if dry_run:
            changed += 1
            continue
        # Include scope and both observed values to avoid clobbering a newer
        # concurrent writer; mismatches remain for a subsequent scan.
        update = LEADS.update().where(
            LEADS.c.id == row.id, LEADS.c.tenant_id == tenant_id,
            LEADS.c.environment_id == environment_id,
            LEADS.c.phone.is_not_distinct_from(row.phone),
            LEADS.c.phone_e164.is_not_distinct_from(row.phone_e164),
        ).values(phone_e164=normalized)
        result = connection.execute(update)
        if result.rowcount == 1:
            changed += 1
        elif result.rowcount == 0:
            conflicts += 1
        else:
            raise RuntimeError("unexpected update row count")
    return BatchReport(len(rows), changed, invalid, conflicts, str(rows[-1].id) if rows else None, dry_run)


def set_tenant_scope(connection: Connection, tenant_id: uuid.UUID) -> None:
    """Set transaction-local PostgreSQL RLS context; never grants privileges."""
    if not isinstance(tenant_id, uuid.UUID):
        raise ValueError("tenant UUID is required")
    if connection.dialect.name == "postgresql":
        connection.execute(sa.text("SELECT set_config('app.tenant_id', :tenant_id, true)"),
                           {"tenant_id": str(tenant_id)})


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--tenant-id", required=True, type=uuid.UUID)
    parser.add_argument("--environment-id", required=True, type=uuid.UUID)
    parser.add_argument("--after", type=uuid.UUID)
    parser.add_argument("--limit", type=int, default=5000)
    parser.add_argument("--commit", action="store_true", help="write this one batch; default is dry-run")
    args = parser.parse_args(argv)
    url = os.environ.get("VOXDESK_DATABASE_URL")
    if not url:
        parser.error("VOXDESK_DATABASE_URL must be set")
    engine = None
    try:
        engine = sa.create_engine(url, hide_parameters=True)
        with engine.begin() as connection:
            set_tenant_scope(connection, args.tenant_id)
            report = backfill_batch(connection, tenant_id=args.tenant_id, environment_id=args.environment_id,
                                    after=args.after, limit=args.limit, dry_run=not args.commit)
        print(json.dumps(asdict(report), sort_keys=True))
        return 1 if report.conflicts else 0
    except Exception as exc:
        # No URL, SQL parameters, phone, connection string or traceback.
        print(json.dumps({"status": "failed", "error_type": type(exc).__name__}))
        return 2
    finally:
        if engine is not None:
            engine.dispose()


if __name__ == "__main__":
    import sys as _console

    _console.stdout.reconfigure(encoding="utf-8")
    _console.stderr.reconfigure(encoding="utf-8")
    raise SystemExit(main())
