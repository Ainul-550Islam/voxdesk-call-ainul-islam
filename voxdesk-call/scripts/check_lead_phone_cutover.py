#!/usr/bin/env python3
"""Read-only, single-page lead phone consistency report, NOT a cutover gate.

This intentionally never authorizes indexed-only DNC lookup: it cannot prove
visibility across tenants, simultaneous writes, DNC-entry normalization,
policy scope, consent behavior, database index readiness, or actual dial-path
coverage. The existing DNC scan must remain enabled.
"""
from __future__ import annotations

import argparse
from dataclasses import asdict
import json
import os
import uuid

import sqlalchemy as sa
from sqlalchemy.engine import Connection

from scripts.backfill_lead_phone_e164 import backfill_batch, set_tenant_scope


def audit_batch(connection: Connection, *, tenant_id: uuid.UUID, environment_id: uuid.UUID,
                after: uuid.UUID | None = None, limit: int = 5000) -> dict:
    report = backfill_batch(connection, tenant_id=tenant_id, environment_id=environment_id,
                            after=after, limit=limit, dry_run=True)
    return {"status": "sample_only", "cutover_authorized": False, "batch": asdict(report)}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--tenant-id", required=True, type=uuid.UUID)
    parser.add_argument("--environment-id", required=True, type=uuid.UUID)
    parser.add_argument("--after", type=uuid.UUID)
    parser.add_argument("--limit", type=int, default=5000)
    args = parser.parse_args(argv)
    url = os.environ.get("VOXDESK_DATABASE_URL")
    if not url:
        parser.error("VOXDESK_DATABASE_URL must be set")
    engine = None
    try:
        engine = sa.create_engine(url, hide_parameters=True)
        with engine.begin() as connection:
            set_tenant_scope(connection, args.tenant_id)
            result = audit_batch(connection, tenant_id=args.tenant_id, environment_id=args.environment_id,
                                 after=args.after, limit=args.limit)
        print(json.dumps(result, sort_keys=True))
        return 0
    except Exception as exc:
        print(json.dumps({"status": "failed", "error_type": type(exc).__name__, "cutover_authorized": False}))
        return 2
    finally:
        if engine is not None:
            engine.dispose()


if __name__ == "__main__":
    import sys as _console

    _console.stdout.reconfigure(encoding="utf-8")
    _console.stderr.reconfigure(encoding="utf-8")
    raise SystemExit(main())
