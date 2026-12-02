"""SQLite state for the synthetic offline matrix, not a money ledger.

All claimed synthetic units remain consumed even on failure or interruption.
In-flight cells are never automatically retried; no lease expires. Local SQLite
transaction locking is not a distributed execution or provider-spend guarantee.
"""
from __future__ import annotations

import json
import secrets
import sqlite3
from contextlib import closing
from pathlib import Path
from typing import Any

from bench.matrix_plan import MatrixPlan, digest_json


class MatrixStateError(RuntimeError):
    """State does not match the requested plan or claim."""


class MatrixStore:
    def __init__(self, path: Path):
        self.path = Path(path)
        if self.path.is_symlink() or not self.path.parent.is_dir():
            raise MatrixStateError("database must have an existing parent and not be a symlink")

    def _connect(self) -> sqlite3.Connection:
        if self.path.is_symlink():
            raise MatrixStateError("database path must not be a symlink")
        conn = sqlite3.connect(str(self.path), timeout=15, isolation_level=None)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA busy_timeout=15000")
        conn.execute("PRAGMA synchronous=FULL")
        return conn

    def initialize(self, plan: MatrixPlan) -> None:
        if not isinstance(plan, MatrixPlan) or digest_json(plan.payload) != plan.sha256:
            raise MatrixStateError("invalid or mutated plan")
        text = json.dumps(plan.payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False)
        with closing(self._connect()) as conn:
            conn.execute("BEGIN IMMEDIATE")
            try:
                objects = {(r[0], r[1]) for r in conn.execute("SELECT type,name FROM sqlite_master WHERE name NOT LIKE 'sqlite_%'")}
                if not objects:
                    conn.execute("CREATE TABLE matrix_meta (key TEXT PRIMARY KEY, value TEXT NOT NULL)")
                    conn.execute("""CREATE TABLE matrix_cases (
                        case_id TEXT PRIMARY KEY, scenario_id TEXT NOT NULL, scenario_sha256 TEXT NOT NULL,
                        seed INTEGER NOT NULL, reserved_units INTEGER NOT NULL CHECK(reserved_units > 0),
                        status TEXT NOT NULL CHECK(status IN ('pending','running','finished','unknown')),
                        claim_token TEXT, result_json TEXT)""")
                    conn.executemany("INSERT INTO matrix_meta(key,value) VALUES (?,?)", [
                        ("schema", "voxdesk.offline_matrix_state/v1"), ("plan_sha256", plan.sha256),
                        ("plan_json", text), ("budget_units", str(plan.payload["budget_units"]))])
                    conn.executemany(
                        "INSERT INTO matrix_cases(case_id,scenario_id,scenario_sha256,seed,reserved_units,status) VALUES (?,?,?,?,?,'pending')",
                        [(c["case_id"], c["scenario_id"], c["scenario_sha256"], c["seed"], c["reserved_units"])
                         for c in plan.payload["cases"]],
                    )
                elif objects != {("table", "matrix_meta"), ("table", "matrix_cases")}:
                    raise MatrixStateError("database is not a dedicated offline matrix store")
                meta = dict(conn.execute("SELECT key,value FROM matrix_meta"))
                if (meta.get("schema") != "voxdesk.offline_matrix_state/v1"
                        or meta.get("plan_sha256") != plan.sha256 or meta.get("plan_json") != text
                        or meta.get("budget_units") != str(plan.payload["budget_units"])):
                    raise MatrixStateError("database belongs to a different or incompatible plan")
                actual = {tuple(r) for r in conn.execute("SELECT case_id,scenario_id,scenario_sha256,seed,reserved_units FROM matrix_cases")}
                expected = {(c["case_id"], c["scenario_id"], c["scenario_sha256"], c["seed"], c["reserved_units"])
                            for c in plan.payload["cases"]}
                if actual != expected:
                    raise MatrixStateError("stored cases do not match the immutable plan")
                conn.commit()
            except BaseException:
                conn.rollback()
                raise

    def claim_next(self) -> dict[str, Any] | None:
        """Atomically spend synthetic units and claim one pending case."""
        with closing(self._connect()) as conn:
            conn.execute("BEGIN IMMEDIATE")
            try:
                row = conn.execute("SELECT value FROM matrix_meta WHERE key='budget_units'").fetchone()
                if row is None:
                    raise MatrixStateError("store is not initialized")
                budget = int(row[0])
                consumed = conn.execute("SELECT COALESCE(SUM(reserved_units),0) FROM matrix_cases WHERE status != 'pending'").fetchone()[0]
                remaining = budget - consumed
                item = conn.execute("SELECT * FROM matrix_cases WHERE status='pending' AND reserved_units <= ? ORDER BY case_id LIMIT 1", (remaining,)).fetchone()
                if item is None:
                    conn.commit()
                    return None
                token = secrets.token_hex(16)
                updated = conn.execute("UPDATE matrix_cases SET status='running', claim_token=? WHERE case_id=? AND status='pending'", (token, item["case_id"]))
                if updated.rowcount != 1:
                    raise MatrixStateError("claim lost")
                conn.commit()
                return {"case_id": item["case_id"], "scenario_id": item["scenario_id"],
                        "scenario_sha256": item["scenario_sha256"], "seed": item["seed"],
                        "reserved_units": item["reserved_units"], "claim_token": token}
            except BaseException:
                conn.rollback()
                raise

    def finish(self, case_id: str, token: str, result: dict[str, bool]) -> None:
        if not isinstance(result, dict) or set(result) != {"workflow_passed", "judge_passed", "tool_passed"} or any(type(v) is not bool for v in result.values()):
            raise MatrixStateError("result must contain only three boolean fields")
        self._transition(case_id, token, "finished", json.dumps(result, sort_keys=True))

    def mark_unknown(self, case_id: str, token: str) -> None:
        self._transition(case_id, token, "unknown", None)

    def _transition(self, case_id: str, token: str, state: str, result_json: str | None) -> None:
        with closing(self._connect()) as conn:
            conn.execute("BEGIN IMMEDIATE")
            try:
                updated = conn.execute(
                    "UPDATE matrix_cases SET status=?,result_json=?,claim_token=NULL WHERE case_id=? AND claim_token=? AND status='running'",
                    (state, result_json, case_id, token),
                )
                if updated.rowcount != 1:
                    raise MatrixStateError("claim is absent or no longer active")
                conn.commit()
            except BaseException:
                conn.rollback()
                raise

    def summary(self) -> dict[str, Any]:
        with closing(self._connect()) as conn:
            # One read transaction yields a consistent accounting snapshot.
            conn.execute("BEGIN")
            meta = dict(conn.execute("SELECT key,value FROM matrix_meta"))
            rows = conn.execute("SELECT case_id,scenario_id,seed,reserved_units,status,result_json FROM matrix_cases ORDER BY case_id").fetchall()
            budget = int(meta["budget_units"])
            counts = {state: 0 for state in ("pending", "running", "finished", "unknown")}
            cases = []
            consumed = 0
            for row in rows:
                counts[row["status"]] += 1
                if row["status"] != "pending":
                    consumed += row["reserved_units"]
                cases.append({"case_id": row["case_id"], "scenario_id": row["scenario_id"],
                              "seed": row["seed"], "status": row["status"],
                              "result": json.loads(row["result_json"]) if row["result_json"] else None})
            conn.commit()
            return {"schema": "voxdesk.offline_matrix_result/v1", "plan_sha256": meta["plan_sha256"],
                    "mode": "deterministic_reference_only", "provider_fakes": True,
                    "self_reported": True, "independent_evaluation": False,
                    "synthetic_budget_units": budget, "synthetic_units_consumed": consumed,
                    "synthetic_units_remaining": budget - consumed, "counts": counts, "cases": cases}
