"""Pure FTC subscription verification lifecycle; no secrets or provider I/O.

A VERIFIED state returned here is a local state transition, not independent
proof of FTC verification. The integration layer must authenticate external
confirmation, encrypt identifiers, enforce tenant scope and persist conditional
updates atomically.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from enum import Enum


class SanStatus(str, Enum):
    NOT_SET = "not_set"
    PENDING = "pending"
    VERIFIED = "verified"
    REJECTED = "rejected"
    EXPIRED = "expired"


@dataclass(frozen=True)
class SanState:
    status: SanStatus = SanStatus.NOT_SET
    generation: int = 0
    verified_at: datetime | None = None
    expires_at: datetime | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.status, SanStatus) or type(self.generation) is not int or self.generation < 0:
            raise ValueError("invalid SAN state or generation")
        if self.status is SanStatus.VERIFIED:
            if self.verified_at is None or self.expires_at is None:
                raise ValueError("verified state requires verification and expiry timestamps")
            if _utc(self.expires_at) <= _utc(self.verified_at):
                raise ValueError("expiry must be after verification")
        elif self.verified_at is not None or self.expires_at is not None:
            raise ValueError("only a verified state may contain verification timestamps")


def _utc(value: datetime) -> datetime:
    if not isinstance(value, datetime) or value.tzinfo is None or value.utcoffset() is None:
        raise ValueError("timestamp must be timezone-aware")
    return value.astimezone(timezone.utc)


def credentials_changed(state: SanState) -> SanState:
    """Invalidate previous verification and advance the fencing generation."""
    return SanState(SanStatus.NOT_SET, state.generation + 1)


def begin_verification(state: SanState) -> SanState:
    if state.status not in (SanStatus.NOT_SET, SanStatus.REJECTED, SanStatus.EXPIRED):
        raise ValueError("verification cannot begin from this status")
    return SanState(SanStatus.PENDING, state.generation + 1)


def accept_verification(
    state: SanState, *, generation: int, checked_at: datetime, expires_at: datetime,
) -> SanState:
    if state.status is not SanStatus.PENDING or type(generation) is not int or generation != state.generation:
        raise ValueError("stale or non-pending verification")
    return SanState(SanStatus.VERIFIED, generation, checked_at, expires_at)


def reject_verification(state: SanState, *, generation: int) -> SanState:
    if state.status is not SanStatus.PENDING or type(generation) is not int or generation != state.generation:
        raise ValueError("stale or non-pending verification")
    return SanState(SanStatus.REJECTED, generation)


def expire_if_due(state: SanState, *, now: datetime) -> SanState:
    current = _utc(now)
    if state.status is SanStatus.VERIFIED and state.expires_at is not None and _utc(state.expires_at) <= current:
        return SanState(SanStatus.EXPIRED, state.generation)
    return state


def is_usable(state: SanState, *, now: datetime) -> bool:
    current = _utc(now)
    return bool(
        state.status is SanStatus.VERIFIED
        and state.verified_at is not None and _utc(state.verified_at) <= current
        and state.expires_at is not None and current < _utc(state.expires_at)
    )
