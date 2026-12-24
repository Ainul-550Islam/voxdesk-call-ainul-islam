"""Immutable plans for the *offline reference-agent* matrix only.

Unit reservations are synthetic counters, not currency, provider estimates or
a live spend cap. The plan hash fingerprints scenario input and selected source
files, but does not fingerprint the complete environment or dependencies.
"""
from __future__ import annotations

import hashlib
import json
import math
import re
from dataclasses import dataclass
from typing import Any

_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,99}\Z")
_HASH = re.compile(r"[0-9a-f]{64}\Z")
MAX_CELLS = 10000
MAX_UNITS = 10**12


def digest_json(value: Any) -> str:
    encoded = json.dumps(value, sort_keys=True, separators=(",", ":"),
                         ensure_ascii=False, allow_nan=False).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


@dataclass(frozen=True)
class MatrixPlan:
    payload: dict[str, Any]
    sha256: str


def build_plan(
    scenarios: list[dict[str, Any]], seeds: list[int], *,
    budget_units: int, units_per_case: int, max_turns: int,
    noisy_error_rate: float, engine_fingerprint: str,
) -> MatrixPlan:
    if not isinstance(scenarios, list) or not scenarios or not isinstance(seeds, list) or not seeds:
        raise ValueError("scenarios and seeds are required")
    if len(scenarios) * len(seeds) > MAX_CELLS:
        raise ValueError("matrix too large")
    if type(budget_units) is not int or not 1 <= budget_units <= MAX_UNITS:
        raise ValueError("invalid synthetic budget")
    if type(units_per_case) is not int or not 1 <= units_per_case <= MAX_UNITS:
        raise ValueError("invalid synthetic case units")
    if type(max_turns) is not int or not 1 <= max_turns <= 25:
        raise ValueError("invalid turn count")
    if type(noisy_error_rate) not in (float, int) or not math.isfinite(noisy_error_rate) or not 0 <= noisy_error_rate <= 1:
        raise ValueError("invalid error rate")
    if not isinstance(engine_fingerprint, str) or not _HASH.fullmatch(engine_fingerprint):
        raise ValueError("engine fingerprint must be a SHA-256 hex digest")
    if any(type(seed) is not int or not -(2**63) <= seed < 2**63 for seed in seeds) or len(set(seeds)) != len(seeds):
        raise ValueError("seeds must be distinct signed 64-bit integers")
    items = []
    seen: set[str] = set()
    for scenario in scenarios:
        if not isinstance(scenario, dict):
            raise ValueError("scenario must be a mapping")
        identifier = scenario.get("id")
        if not isinstance(identifier, str) or not _ID.fullmatch(identifier) or identifier in seen:
            raise ValueError("scenario IDs must be unique and safe")
        for key in ("vertical", "persona", "goal"):
            if not isinstance(scenario.get(key), str) or not scenario[key].strip() or len(scenario[key]) > 4000:
                raise ValueError(f"invalid scenario {key}")
        if not isinstance(scenario.get("expected_tool_calls"), list) or not isinstance(scenario.get("pass_criteria"), list):
            raise ValueError("scenario tools and criteria must be lists")
        seen.add(identifier)
        scenario_hash = digest_json(scenario)
        for seed in seeds:
            case_id = digest_json([identifier, seed])
            items.append({"case_id": case_id, "scenario_id": identifier,
                          "scenario_sha256": scenario_hash, "seed": seed,
                          "reserved_units": units_per_case})
    items.sort(key=lambda x: x["case_id"])
    payload = {"schema": "voxdesk.offline_matrix_plan/v1", "mode": "deterministic_reference_only",
               "engine_fingerprint": engine_fingerprint, "budget_units": budget_units,
               "units_per_case": units_per_case, "max_turns": max_turns,
               "noisy_error_rate": float(noisy_error_rate), "cases": items}
    return MatrixPlan(payload=payload, sha256=digest_json(payload))
