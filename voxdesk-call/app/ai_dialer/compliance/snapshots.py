"""Pure screening-snapshot freshness policy; no automatic state changes."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Iterable

from .provider import CheckStatus


@dataclass(frozen=True)
class ScreeningSnapshot:
    contact_id: str
    check_name: str
    status: CheckStatus
    checked_at: datetime
    expires_at: datetime | None = None


def _utc(value: datetime, name: str) -> datetime:
    if not isinstance(value, datetime) or value.tzinfo is None or value.utcoffset() is None:
        raise ValueError(f"{name} must be timezone-aware")
    return value.astimezone(timezone.utc)


def needs_refresh(snapshot: ScreeningSnapshot, *, now: datetime, max_age_days: int = 31) -> bool:
    """Return True if snapshot is unsafe to reuse for a new attempt.

    Missing, future, expired, error or unsure provider outcomes need separate
    handling by the caller. Unsupported-region skips are not treated as fresh;
    an integration layer must re-establish applicability rather than reusing a
    skip blindly after jurisdiction or configuration changes.
    """
    if type(max_age_days) is not int or max_age_days < 0:
        raise ValueError("max_age_days must be a non-negative integer")
    now_utc = _utc(now, "now")
    checked = _utc(snapshot.checked_at, "checked_at")
    if snapshot.status is not CheckStatus.PASS or checked > now_utc:
        return True
    if now_utc - checked > timedelta(days=max_age_days):
        return True
    if snapshot.expires_at is not None and _utc(snapshot.expires_at, "expires_at") <= now_utc:
        return True
    return False


def stale_contacts(
    snapshots: Iterable[ScreeningSnapshot], *, now: datetime, max_age_days: int = 31,
) -> frozenset[str]:
    """Return IDs requiring refresh; missing required snapshots need a caller check."""
    result: set[str] = set()
    for snapshot in snapshots:
        if not isinstance(snapshot, ScreeningSnapshot) or not snapshot.contact_id:
            raise ValueError("invalid snapshot")
        if needs_refresh(snapshot, now=now, max_age_days=max_age_days):
            result.add(snapshot.contact_id)
    return frozenset(result)
