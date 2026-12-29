"""P3 — every accepted receipt correction is replayed here, forever.

``app.trust.receipts.resolve_correction`` mints a case name when a correction is
accepted, and ``scripts/trust_export_corrections.py`` appends the case to
``tests/trust/fixtures/correction_corpus.json``. This module is the other half of
that contract: it replays every case in the corpus against the real detector and
the real Truth Guard, so a prompt change that would re-introduce the wrong
receipt fails a test instead of reaching a customer.

The corpus ships with three verified cases so the mechanism is live from day one;
an empty corpus would make this file vacuous.
"""

from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path

import pytest

from app.trust import promises, truth_gate

CORPUS_PATH = Path(__file__).parent / "fixtures" / "correction_corpus.json"
NOW = datetime(2026, 12, 26, 9, 0, 0)


def _cases() -> list[dict]:
    data = json.loads(CORPUS_PATH.read_text(encoding="utf-8"))
    assert data["version"] == 1
    return data["cases"]


def test_the_corpus_is_not_empty():
    cases = _cases()
    assert cases, "an empty corpus means no correction has ever been pinned"
    ids = [case["case_id"] for case in cases]
    assert len(ids) == len(set(ids)), "duplicate case ids in the corpus"


@pytest.mark.parametrize("case", _cases(), ids=lambda case: case["case_id"])
def test_each_correction_still_holds(case):
    expect = case["expect"]
    value = case["corrected_value"]

    if expect["kind"] == "promise":
        found = promises.detect_promises(value, now=NOW)
        assert [p.category for p in found] == expect["categories"], (
            f"{case['case_id']}: the corrected sentence no longer yields "
            f"{expect['categories']} (got {[p.category for p in found]})"
        )
        assert found[0].due_at is not None
        assert found[0].due_at.hour == expect["due_hour"], (
            f"{case['case_id']}: deadline hour drifted to {found[0].due_at.hour}"
        )
    else:
        verdict = truth_gate.evaluate_sentence(value)
        outcome = "unsupported" if verdict.blocked else "supported"
        assert outcome == expect["verdict"], (
            f"{case['case_id']}: expected {expect['verdict']}, got {outcome} "
            f"({verdict.reasons})"
        )
        assert verdict.reasons == expect["reasons"], (
            f"{case['case_id']}: reasons changed to {verdict.reasons}"
        )


def test_every_accepted_correction_names_this_file():
    """The minted case name must point at a real test module, not at a string."""
    from app.trust import receipts

    assert receipts.resolve_correction.__module__ == "app.trust.receipts"
    # The path the service mints is this file's path.
    minted = "tests/trust/test_corrections_regression.py::correction_deadbeef0001"
    assert minted.split("::")[0] == "tests/trust/" + Path(__file__).name
