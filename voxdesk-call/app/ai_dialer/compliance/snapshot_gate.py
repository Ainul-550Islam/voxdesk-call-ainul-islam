"""Pure completeness/freshness precheck; not an atomic call admission gate."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Iterable

from .snapshots import ScreeningSnapshot, needs_refresh


@dataclass(frozen=True)
class SnapshotAssessment:
    complete_and_fresh: bool
    reasons: tuple[str, ...]


def assess_required_snapshots(
    *,
    contact_id: str,
    required_checks: frozenset[str],
    snapshots: Iterable[ScreeningSnapshot],
    now: datetime,
    max_age_days: int = 31,
) -> SnapshotAssessment:
    """Require one fresh PASS per required check for the specified contact.

    All records must already be scoped by the caller's authenticated tenant,
    environment, campaign, configuration and provider identity. The caller
    must build required_checks from the authoritative policy, not user input.
    Duplicates are rejected rather than guessing which record is current.
    Unsupported-region and unsure results require separate revalidation.
    A positive assessment does not permit dialing or replace live DNC checks.
    """
    if not isinstance(contact_id, str) or not contact_id.strip():
        raise ValueError("contact_id is required")
    if not isinstance(required_checks, frozenset) or any(not isinstance(x, str) or not x.strip() for x in required_checks):
        raise ValueError("required_checks must be a frozen set of names")
    if type(max_age_days) is not int or max_age_days < 0:
        raise ValueError("max_age_days must be a non-negative integer")
    if not isinstance(now, datetime) or now.tzinfo is None or now.utcoffset() is None:
        raise ValueError("now must be timezone-aware")
    by_check: dict[str, ScreeningSnapshot] = {}
    reasons: list[str] = []
    for snapshot in snapshots:
        if not isinstance(snapshot, ScreeningSnapshot) or snapshot.contact_id != contact_id:
            raise ValueError("snapshot contact mismatch or invalid snapshot")
        if snapshot.check_name in by_check:
            raise ValueError("duplicate snapshot for a check")
        by_check[snapshot.check_name] = snapshot
    for name in sorted(required_checks):
        snapshot = by_check.get(name)
        if snapshot is None:
            reasons.append(f"missing:{name}")
        elif needs_refresh(snapshot, now=now, max_age_days=max_age_days):
            reasons.append(f"refresh:{name}")
    return SnapshotAssessment(not reasons, tuple(reasons))
