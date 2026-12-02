"""Pure minimum-start calculation for the optional seven-day verification wait.

This function does not purchase a number, check a trust profile, verify any
carrier, establish fees, or authorize a campaign. Those are separate required
integration checks.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone


@dataclass(frozen=True)
class VerificationSchedule:
    start_at: datetime
    delayed: bool
    verification_required: bool


def schedule_verification(
    *,
    requested_start: datetime,
    purchased_at: datetime,
    country: str,
    newly_purchased: bool,
    verify_first: bool,
) -> VerificationSchedule:
    """Apply a minimum seven elapsed days for newly purchased US numbers."""
    for name, value in (("requested_start", requested_start), ("purchased_at", purchased_at)):
        if not isinstance(value, datetime) or value.tzinfo is None or value.utcoffset() is None:
            raise ValueError(f"{name} must be timezone-aware")
    if country not in ("US", "CA", "OTHER"):
        raise ValueError("country must be US, CA, or OTHER")
    if type(newly_purchased) is not bool or type(verify_first) is not bool:
        raise ValueError("newly_purchased and verify_first must be booleans")
    required = country == "US" and newly_purchased and verify_first
    if not required:
        return VerificationSchedule(requested_start, False, False)
    minimum_utc = purchased_at.astimezone(timezone.utc) + timedelta(days=7)
    if requested_start.astimezone(timezone.utc) >= minimum_utc:
        return VerificationSchedule(requested_start, False, True)
    return VerificationSchedule(minimum_utc.astimezone(requested_start.tzinfo), True, True)
