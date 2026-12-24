"""Resumable synthetic reference-agent matrix. Not a live benchmark or spend cap.

Run with `python -m bench.offline_matrix`; this intentionally has no live or
external-agent options. Actual provider charging and remote execution are not
controlled by this code. The state database must be on a local trusted filesystem.
"""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import sqlite3
from pathlib import Path
from typing import Any

import yaml

from bench.matrix_plan import MatrixPlan, build_plan, digest_json
from bench.matrix_store import MatrixStateError, MatrixStore
from bench.run_bench import load_all_scenarios, run_single_scenario

ROOT = Path(__file__).resolve().parents[1]


def engine_fingerprint() -> str:
    """Hash selected implementation sources, not installed dependencies or data."""
    paths = (
        "bench/matrix.py",
        "bench/offline_matrix.py",
        "bench/matrix_plan.py",
        "bench/matrix_store.py",
        "bench/run_bench.py",
        "app/services/simulation_caller.py",
    )
    digest = hashlib.sha256()
    for rel in paths:
        data = (ROOT / rel).read_bytes()
        name = rel.encode("utf-8")
        digest.update(len(name).to_bytes(4, "big"))
        digest.update(name)
        digest.update(len(data).to_bytes(8, "big"))
        digest.update(data)
    return digest.hexdigest()


def _scenario_map(plan: MatrixPlan, scenarios: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    # Copy inputs to prevent caller mutation after validation. Values are JSON
    # data from the scenario loader; NaN and unsupported objects fail closed.
    copies = json.loads(json.dumps(scenarios, ensure_ascii=False, allow_nan=False))
    by_id = {item["id"]: item for item in copies}
    if len(by_id) != len(copies):
        raise MatrixStateError("duplicate scenario IDs")
    expected = {case["scenario_id"]: case["scenario_sha256"] for case in plan.payload["cases"]}
    if set(by_id) != set(expected) or any(digest_json(by_id[k]) != h for k, h in expected.items()):
        raise MatrixStateError("scenario content differs from the stored plan")
    return by_id


async def run_offline_matrix(
    plan: MatrixPlan,
    scenarios: list[dict[str, Any]],
    store: MatrixStore,
    *,
    max_new_cases: int = 10,
) -> dict[str, Any]:
    """Claim and run bounded synthetic cases, preserving incomplete claims.

    A zero exit/return means this invocation ran successfully, not that all
    cases finished. Failures after a claim retain its units and mark it unknown.
    A process crash leaves it running and it is never automatically re-claimed.
    """
    if type(max_new_cases) is not int or not 0 <= max_new_cases <= 10000:
        raise ValueError("invalid per-invocation case limit")
    if digest_json(plan.payload) != plan.sha256:
        raise MatrixStateError("plan was modified")
    # Work from a private snapshot; the caller retains a mutable plan object.
    snapshot = MatrixPlan(json.loads(json.dumps(plan.payload, allow_nan=False)), plan.sha256)
    if digest_json(snapshot.payload) != snapshot.sha256:
        raise MatrixStateError("plan changed during snapshot")
    plan = snapshot
    by_id = _scenario_map(plan, scenarios)
    store.initialize(plan)
    for _ in range(max_new_cases):
        claim = store.claim_next()
        if claim is None:
            break
        try:
            scenario = by_id[claim["scenario_id"]]
            if digest_json(scenario) != claim["scenario_sha256"]:
                raise MatrixStateError("scenario changed after claim")
            raw = await run_single_scenario(
                scenario,
                seed=claim["seed"],
                live_llm=False,
                llm_provider="unused",
                llm_model="unused",
                max_turns=plan.payload["max_turns"],
                noisy_error_rate=plan.payload["noisy_error_rate"],
                external_agent_url=None,
                http_client=None,
            )
            result = {
                "workflow_passed": raw["workflow_passed"],
                "judge_passed": raw["judge_passed"],
                "tool_passed": raw["tool_eval"]["passed"],
            }
            store.finish(claim["case_id"], claim["claim_token"], result)
        except BaseException:
            # If SQLite itself is unavailable, a running claim remains held.
            try:
                store.mark_unknown(claim["case_id"], claim["claim_token"])
            except Exception:
                pass
            raise
    report = store.summary()
    report["complete"] = report["counts"]["finished"] == len(plan.payload["cases"])
    report["budget_kind"] = "simulated_units_not_currency"
    return report


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--database", type=Path, required=True, help="dedicated local SQLite state file"
    )
    parser.add_argument("--scenarios-dir", type=Path, default=ROOT / "bench/scenarios")
    parser.add_argument("--seeds", default="20261107", help="comma-separated integer seeds")
    parser.add_argument("--simulated-budget-units", type=int, required=True)
    parser.add_argument("--units-per-case", type=int, default=1)
    parser.add_argument("--max-turns", type=int, default=4)
    parser.add_argument("--noisy-error-rate", type=float, default=0.08)
    parser.add_argument("--max-new-cases", type=int, default=10)
    args = parser.parse_args(argv)
    try:
        seeds = [int(s.strip()) for s in args.seeds.split(",")]
        scenarios = load_all_scenarios(args.scenarios_dir)
        plan = build_plan(
            scenarios,
            seeds,
            budget_units=args.simulated_budget_units,
            units_per_case=args.units_per_case,
            max_turns=args.max_turns,
            noisy_error_rate=args.noisy_error_rate,
            engine_fingerprint=engine_fingerprint(),
        )
        report = asyncio.run(
            run_offline_matrix(
                plan, scenarios, MatrixStore(args.database), max_new_cases=args.max_new_cases
            )
        )
    except (
        OSError,
        UnicodeError,
        ValueError,
        TypeError,
        KeyError,
        RuntimeError,
        sqlite3.Error,
        yaml.YAMLError,
    ) as exc:
        parser.exit(2, f"offline matrix error: {type(exc).__name__}\n")
    print(json.dumps(report, indent=2, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
