"""Render an explicitly offline status report from an untrusted matrix JSON.

This cannot authenticate a result file, verify a run, or produce a live
leaderboard. It deliberately omits scenario text and pass-rate claims.
"""
from __future__ import annotations

import argparse
import json
import re
from pathlib import Path
from typing import Any

_STATES = ("pending", "running", "finished", "unknown")
_HASH = re.compile(r"[0-9a-f]{64}\Z")


def render_offline_summary(report: Any) -> str:
    if not isinstance(report, dict) or report.get("schema") != "voxdesk.offline_matrix_result/v1":
        raise ValueError("unsupported report")
    if (report.get("mode") != "deterministic_reference_only" or report.get("provider_fakes") is not True
            or report.get("self_reported") is not True or report.get("independent_evaluation") is not False
            or report.get("budget_kind") != "simulated_units_not_currency"):
        raise ValueError("only explicitly synthetic offline reports are accepted")
    identifier = report.get("plan_sha256")
    counts, cases = report.get("counts"), report.get("cases")
    if not isinstance(identifier, str) or not _HASH.fullmatch(identifier):
        raise ValueError("invalid plan digest")
    if not isinstance(counts, dict) or set(counts) != set(_STATES) or any(type(x) is not int or x < 0 for x in counts.values()):
        raise ValueError("invalid counts")
    if not isinstance(cases, list) or not 1 <= len(cases) <= 10000 or len(cases) != sum(counts.values()):
        raise ValueError("invalid case list")
    observed = {key: 0 for key in _STATES}
    seen = set()
    for case in cases:
        if not isinstance(case, dict) or case.get("status") not in _STATES:
            raise ValueError("invalid case status")
        case_id = case.get("case_id")
        if not isinstance(case_id, str) or not _HASH.fullmatch(case_id) or case_id in seen:
            raise ValueError("invalid or duplicate case ID")
        seen.add(case_id)
        observed[case["status"]] += 1
    if observed != counts:
        raise ValueError("case counts do not match")
    budget, consumed, remaining = (report.get(k) for k in
                                   ("synthetic_budget_units", "synthetic_units_consumed", "synthetic_units_remaining"))
    if any(type(x) is not int or x < 0 for x in (budget, consumed, remaining)) or consumed + remaining != budget:
        raise ValueError("invalid synthetic units")
    complete = report.get("complete")
    if type(complete) is not bool or complete != (counts["finished"] == len(cases)):
        raise ValueError("invalid completion flag")
    return (
        "# Offline synthetic benchmark — CI smoke status\n\n"
        "This report is self-reported and unverified; it is not a live-provider, "
        "independent or comparative benchmark. The input JSON is not authenticated.\n\n"
        f"- Plan SHA-256: `{identifier}`\n"
        f"- Complete: {'yes' if complete else 'no'}\n"
        f"- Cases: {len(cases)}; finished: {counts['finished']}; pending: {counts['pending']}; "
        f"running: {counts['running']}; unknown: {counts['unknown']}\n"
        f"- Synthetic units: {consumed} consumed of {budget}; {remaining} remaining. "
        "These units are not money or a provider spend cap.\n"
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("input", type=Path)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args(argv)
    try:
        if args.input.stat().st_size > 10_000_000:
            raise ValueError("input too large")
        data = json.loads(args.input.read_text(encoding="utf-8"))
        text = render_offline_summary(data)
        args.output.write_text(text, encoding="utf-8")
    except (OSError, UnicodeError, ValueError) as exc:
        parser.exit(2, f"offline report error: {type(exc).__name__}\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
