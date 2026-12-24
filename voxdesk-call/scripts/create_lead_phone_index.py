#!/usr/bin/env python3
"""Inspect or explicitly create the staged PostgreSQL lead phone index.

Default mode is read-only. --create runs CREATE INDEX CONCURRENTLY in an
AUTOCOMMIT connection under a session advisory lock, then validates the actual
catalog. An invalid or differently defined existing index is never dropped or
silently accepted; review and remediation belong to an operator. This command
cannot prove backfill completeness or authorize a switch to indexed DNC.
"""
from __future__ import annotations

import argparse
import json
import os
import re

import sqlalchemy as sa
from sqlalchemy.engine import Engine


INDEX_NAME = "ix_leads_tenant_env_phone_e164"
_COLUMNS = ("tenant_id", "environment_id", "phone_e164")
_SCHEMA = re.compile(r"[a-z_][a-z0-9_]{0,62}\Z", re.ASCII)
# Independent maintenance command lock; not the application's migration lock.
_LOCK_ID = 846239114900122


_INSPECT = sa.text("""
SELECT tab.relname AS table_name, am.amname AS method,
       ind.indisvalid AS valid, ind.indisready AS ready, ind.indislive AS live,
       ind.indisunique AS is_unique, ind.indnkeyatts AS key_count,
       ind.indnatts AS total_count,
       NOT EXISTS (SELECT 1 FROM unnest(ind.indclass::oid[]) AS o(opclass_oid)
                   JOIN pg_opclass opc ON opc.oid = o.opclass_oid
                   WHERE NOT opc.opcdefault) AS default_opclasses,
       (SELECT bool_and(ind.indcollation[k - 1] = a.attcollation AND ind.indoption[k - 1] = 0)
          FROM generate_series(1, ind.indnkeyatts) k
          JOIN pg_attribute a ON a.attrelid = ind.indrelid AND a.attnum = ind.indkey[k - 1]) AS default_order_collation,
       pg_get_expr(ind.indpred, ind.indrelid) AS predicate,
       pg_get_expr(ind.indexprs, ind.indrelid) AS expressions,
       pg_get_indexdef(idx.oid, 1, true) AS col1,
       pg_get_indexdef(idx.oid, 2, true) AS col2,
       pg_get_indexdef(idx.oid, 3, true) AS col3
FROM pg_class idx
JOIN pg_namespace ns ON ns.oid = idx.relnamespace
JOIN pg_index ind ON ind.indexrelid = idx.oid
JOIN pg_class tab ON tab.oid = ind.indrelid
JOIN pg_am am ON am.oid = idx.relam
WHERE ns.nspname = :schema AND idx.relname = :name
""")


def inspect_index(connection: sa.Connection, *, schema: str) -> dict:
    if connection.dialect.name != "postgresql" or not isinstance(schema, str) or not _SCHEMA.fullmatch(schema):
        raise ValueError("PostgreSQL connection and safe explicit schema are required")
    row = connection.execute(_INSPECT, {"schema": schema, "name": INDEX_NAME}).mappings().one_or_none()
    if row is None:
        return {"state": "absent", "cutover_authorized": False}
    matches = (row["table_name"] == "leads" and row["method"] == "btree" and not row["is_unique"]
               and row["key_count"] == row["total_count"] == 3 and row["default_opclasses"]
               and row["default_order_collation"] and row["predicate"] is None
               and row["expressions"] is None and tuple(row[f"col{i}"] for i in (1, 2, 3)) == _COLUMNS)
    ready = matches and row["valid"] and row["ready"] and row["live"]
    return {"state": "ready" if ready else "invalid_or_unexpected", "cutover_authorized": False}


def create_or_inspect(engine: Engine, *, schema: str, create: bool = False) -> dict:
    """Operate on an isolated connection; callers must review privileges/RLS."""
    if engine.dialect.name != "postgresql" or not isinstance(schema, str) or not _SCHEMA.fullmatch(schema) or type(create) is not bool:
        raise ValueError("PostgreSQL, explicit schema and boolean create are required")
    with engine.connect().execution_options(isolation_level="AUTOCOMMIT") as connection:
        if not create:
            return inspect_index(connection, schema=schema)
        locked = connection.execute(sa.text("SELECT pg_try_advisory_lock(:key)"), {"key": _LOCK_ID}).scalar_one()
        if not locked:
            raise RuntimeError("another index operation is in progress")
        try:
            state = inspect_index(connection, schema=schema)
            if state["state"] == "invalid_or_unexpected":
                raise RuntimeError("existing index is invalid or has an unexpected definition")
            if state["state"] == "absent":
                connection.exec_driver_sql("SET lock_timeout = '5s'")
                quote = connection.dialect.identifier_preparer.quote
                connection.exec_driver_sql(
                    f"CREATE INDEX CONCURRENTLY IF NOT EXISTS {quote(INDEX_NAME)} "
                    f"ON {quote(schema)}.{quote('leads')} (tenant_id, environment_id, phone_e164)"
                )
            result = inspect_index(connection, schema=schema)
            if result["state"] != "ready":
                raise RuntimeError("index was not verified ready; manual review required")
            return result
        finally:
            connection.execute(sa.text("SELECT pg_advisory_unlock(:key)"), {"key": _LOCK_ID})


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--schema", required=True)
    parser.add_argument("--create", action="store_true")
    args = parser.parse_args(argv)
    url = os.environ.get("VOXDESK_DATABASE_URL")
    if not url:
        parser.error("VOXDESK_DATABASE_URL must be set")
    engine = None
    try:
        # The application URL uses asyncpg; this command is synchronous, so use psycopg.
        engine = sa.create_engine(url.replace("+asyncpg", "+psycopg", 1), hide_parameters=True)
        print(json.dumps(create_or_inspect(engine, schema=args.schema, create=args.create), sort_keys=True))
        return 0
    except Exception as exc:
        print(json.dumps({"state": "error", "error_type": type(exc).__name__, "cutover_authorized": False}))
        return 2
    finally:
        if engine is not None:
            engine.dispose()


if __name__ == "__main__":
    import sys as _console

    _console.stdout.reconfigure(encoding="utf-8")
    _console.stderr.reconfigure(encoding="utf-8")
    raise SystemExit(main())
