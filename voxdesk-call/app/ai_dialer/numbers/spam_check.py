"""Pure scheduling and reputation-result policy; no provider or database I/O."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from enum import Enum
from typing import Protocol


class ReputationLabel(str, Enum):
    CLEAN = "clean"
    FLAGGED = "flagged"
    UNKNOWN = "unknown"


class ReputationProvider(Protocol):
    async def check(self, number: str) -> ReputationLabel:
        """Return a provider-verified label; errors must not become clean."""


@dataclass(frozen=True)
class ReputationAction:
    alert: bool
    quarantine: bool


def eligible_for_daily_check(*, country: str, local_now: datetime) -> bool:
    """US numbers only, Sunday through Thursday in the supplied local zone."""
    if not isinstance(local_now, datetime) or local_now.tzinfo is None or local_now.utcoffset() is None:
        raise ValueError("local_now must be a timezone-aware datetime")
    if country not in ("US", "CA", "OTHER"):
        raise ValueError("country must be US, CA, or OTHER")
    return country == "US" and local_now.weekday() in (6, 0, 1, 2, 3)


def action_for(label: ReputationLabel, *, spam_action: str = "alert") -> ReputationAction:
    """Choose an action; the caller must persist it and deliver real alerts."""
    if not isinstance(label, ReputationLabel):
        raise ValueError("label must be a ReputationLabel")
    if spam_action not in ("alert", "quarantine"):
        raise ValueError("spam_action must be alert or quarantine")
    if label is ReputationLabel.FLAGGED:
        return ReputationAction(alert=True, quarantine=spam_action == "quarantine")
    if label is ReputationLabel.UNKNOWN:
        # Unknown is not a clean result; require an operator-visible alert.
        return ReputationAction(alert=True, quarantine=False)
    return ReputationAction(alert=False, quarantine=False)
