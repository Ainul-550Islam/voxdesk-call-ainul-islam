#!/usr/bin/env python3
"""Export accepted receipt corrections into the regression corpus.

Accepting a correction in the app mints a case name; this script is what turns the
database rows into the fixture that ``tests/trust/test_corrections_regression.py``
replays. Run it after resolving a dispute, then commit the fixture -- the diff is
the record that the case will be enforced from now on.

    python scripts/trust_export_corrections.py \
        --out tests/trust/fixtures/correction_corpus.json [--tenant <uuid>]

Existing seed cases are preserved: their ``expect`` blocks were computed from the
real detector and re-verified every test run. A newly exported case is appended
with an ``expect`` block computed the same way, so the corpus stays executable
rather than descriptive.
"""

from __future__ import annotations

import argparse
import asyncio
import json
from datetime import datetime
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app.trust import promises, truth_gate  # noqa: E402


def expected_for(field: str, value: str, *, now: datetime | None = None) -> dict:
    """Compute the expectation from the real code, never by hand."""
    if field in ("promise_text", "promise_due_at"):
        found = promises.detect_promises(value, now=now)
        if not found:
            return {"kind": "claim", "verdict": "supported", "reasons": []}
        return {
            "kind": "promise",
            "categories": [promise.category for promise in found],
            "due_hour": found[0].due_at.hour if found[0].due_at else None,
        }
    verdict = truth_gate.evaluate_sentence(value)
    return {
        "kind": "claim",
        "verdict": "unsupported" if verdict.blocked else "supported",
        "reasons": verdict.reasons,
    }


async def _load(tenant_id: str | None) -> list[dict]:
    import uuid as uuid_module

    from app.db.session import get_sessionmaker
    from app.trust.receipts import export_correction_corpus

    async with get_sessionmaker()() as session:
        return await export_correction_corpus(
            session, tenant_id=uuid_module.UUID(tenant_id) if tenant_id else None
        )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--out", type=Path, default=ROOT / "tests/trust/fixtures/correction_corpus.json"
    )
    parser.add_argument("--tenant", default=None, help="limit to one tenant uuid")
    args = parser.parse_args(argv)

    exported = asyncio.run(_load(args.tenant))

    current: dict = {"version": 1, "cases": []}
    if args.out.exists():
        current = json.loads(args.out.read_text(encoding="utf-8"))

    known = {case["case_id"] for case in current.get("cases", [])}
    added = 0
    for entry in exported:
        if entry["case_id"] in known:
            continue
        case = dict(entry)
        case["expect"] = expected_for(entry["field"], entry["corrected_value"])
        current.setdefault("cases", []).append(case)
        known.add(entry["case_id"])
        added += 1

    args.out.write_text(
        json.dumps(current, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
    )
    print(f"{added} new correction case(s) written to {args.out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
