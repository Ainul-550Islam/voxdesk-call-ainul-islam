#!/usr/bin/env python3
"""Compare a small DNC batch with the existing evaluator; aggregate output only.

Use only in an approved tenant-scoped read-only environment. Input is a JSON
array of up to 100 phone strings on stdin; never place phone numbers in shell
arguments or logs. This intentionally runs the old full scans once per phone,
so it can be expensive and must not run automatically in production. A zero
mismatch count cannot prove production safety, RLS, performance or cutover.
"""
from __future__ import annotations

import argparse
import asyncio
from dataclasses import asdict, dataclass
import json
import os
import sys
from typing import Awaitable, Callable
import uuid

from sqlalchemy import text
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from app.telephony.dnc import DncVerdict, evaluate_dnc, evaluate_dnc_many


@dataclass(frozen=True)
class Comparison:
    compared: int
    false_negatives: int
    false_positives: int
    other_mismatches: int
    cutover_authorized: bool = False


async def compare(session, tenant_id: uuid.UUID, phones: list[str], *, environment_id: uuid.UUID | None,
                  agent_id: str | None = None, single: Callable[..., Awaitable[DncVerdict]] = evaluate_dnc,
                  batch: Callable[..., Awaitable[dict[str, DncVerdict]]] = evaluate_dnc_many) -> Comparison:
    """Compare one already-authorized session; return no raw PII."""
    if not isinstance(phones, list) or len(phones) > 100 or any(not isinstance(p, str) for p in phones):
        raise ValueError("provide at most 100 text phones")
    distinct = list(dict.fromkeys(phones))
    batch_results = await batch(session, tenant_id, distinct, environment_id=environment_id, agent_id=agent_id)
    if set(batch_results) != set(distinct):
        raise ValueError("batch result keys differ")
    negatives = positives = other = 0
    for phone in distinct:
        old = await single(session, tenant_id, phone, environment_id=environment_id, agent_id=agent_id)
        new = batch_results[phone]
        if not isinstance(old, DncVerdict) or not isinstance(new, DncVerdict):
            raise ValueError("typed DNC results required")
        if old.blocked and not new.blocked:
            negatives += 1
        elif not old.blocked and new.blocked:
            positives += 1
        elif old != new:
            other += 1
    return Comparison(len(distinct), negatives, positives, other)


async def _run(url: str, args, phones: list[str]) -> Comparison:
    engine = create_async_engine(url, hide_parameters=True)
    try:
        async with async_sessionmaker(engine, expire_on_commit=False)() as session:
            async with session.begin():
                if engine.dialect.name == "postgresql":
                    await session.execute(text("SET TRANSACTION READ ONLY"))
                    await session.execute(text("SELECT set_config('app.tenant_id', :tenant_id, true)"), {"tenant_id": str(args.tenant_id)})
                return await compare(session, args.tenant_id, phones, environment_id=args.environment_id, agent_id=args.agent_id)
    finally:
        await engine.dispose()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--tenant-id", type=uuid.UUID, required=True)
    parser.add_argument("--environment-id", type=uuid.UUID, required=True)
    parser.add_argument("--agent-id")
    parser.add_argument("--ack-legacy-scans", action="store_true")
    args = parser.parse_args(argv)
    if not args.ack_legacy_scans:
        parser.error("--ack-legacy-scans is required")
    url = os.environ.get("VOXDESK_ASYNC_DATABASE_URL")
    if not url:
        parser.error("VOXDESK_ASYNC_DATABASE_URL is required")
    try:
        raw = sys.stdin.buffer.read(65_537)
        if len(raw) > 65_536:
            raise ValueError("input too large")
        phones = json.loads(raw)
        result = asyncio.run(_run(url, args, phones))
        print(json.dumps(asdict(result), sort_keys=True))
        return 1 if result.false_negatives or result.false_positives or result.other_mismatches else 0
    except Exception as exc:
        print(json.dumps({"status": "failed", "error_type": type(exc).__name__, "cutover_authorized": False}))
        return 2


if __name__ == "__main__":
    import sys as _console

    _console.stdout.reconfigure(encoding="utf-8")
    _console.stderr.reconfigure(encoding="utf-8")
    raise SystemExit(main())
