"""Pure retry proposals for transfer legs, not carrier execution.

In particular, a timeout with an unknown remote leg is not retryable until an
authoritative reconciliation has resolved it. Real services must durably fence
attempts, recheck the caller immediately before each send, ensure a fresh leg,
perform cleanup, publish lifecycle events and enforce tenant authorization.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from enum import Enum


class LegOutcome(str, Enum):
    NO_ANSWER = "no_answer"
    REJECTED = "rejected"
    FAILED_TERMINAL = "failed_terminal"
    UNKNOWN = "unknown"
    ACCEPTED = "accepted"


class RetryAction(str, Enum):
    RETRY = "retry"
    WAIT_RECONCILIATION = "wait_reconciliation"
    STOP_CALLER_ENDED = "stop_caller_ended"
    FALLBACK = "fallback"
    COMPLETE = "complete"


@dataclass(frozen=True)
class RetryPolicy:
    max_attempts: int
    backoff_seconds: int
    alternate_targets: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        if type(self.max_attempts) is not int or not 1 <= self.max_attempts <= 100:
            raise ValueError("max_attempts must be 1..100 including the initial leg")
        if type(self.backoff_seconds) is not int or not 0 <= self.backoff_seconds <= 86400:
            raise ValueError("backoff must be 0..86400 seconds")
        if not isinstance(self.alternate_targets, tuple) or any(not isinstance(t, str) or not t.strip() for t in self.alternate_targets):
            raise ValueError("alternate targets must be a tuple of nonempty strings")


@dataclass(frozen=True)
class RetryDecision:
    action: RetryAction
    target: str | None = None
    due_at: datetime | None = None
    attempt_number: int | None = None


def decide_retry(policy: RetryPolicy, *, primary_target: str, completed_attempts: int,
                 outcome: LegOutcome, caller_connected: bool, now: datetime) -> RetryDecision:
    """Propose the next leg after a completed attempt, never issue a provider call.

    Alternate targets are used in order, then the final alternate repeats; with
    no alternates the primary repeats. Caller status is only a snapshot; a
    scheduler must revalidate it atomically at execution time. No retry is
    proposed for unknown outcomes even if the retry cap has been reached.
    """
    if not isinstance(policy, RetryPolicy) or not isinstance(primary_target, str) or not primary_target.strip():
        raise ValueError("policy and primary target are required")
    if type(completed_attempts) is not int or not 1 <= completed_attempts <= policy.max_attempts:
        raise ValueError("completed_attempts must be within the policy cap")
    if type(outcome) is not LegOutcome or type(caller_connected) is not bool:
        raise ValueError("typed outcome and boolean caller status required")
    if not isinstance(now, datetime) or now.tzinfo is None or now.utcoffset() is None:
        raise ValueError("now must be timezone-aware")
    if not caller_connected:
        return RetryDecision(RetryAction.STOP_CALLER_ENDED)
    if outcome is LegOutcome.UNKNOWN:
        return RetryDecision(RetryAction.WAIT_RECONCILIATION)
    if outcome is LegOutcome.ACCEPTED:
        return RetryDecision(RetryAction.COMPLETE)
    if completed_attempts >= policy.max_attempts:
        return RetryDecision(RetryAction.FALLBACK)
    target = (policy.alternate_targets[min(completed_attempts - 1, len(policy.alternate_targets) - 1)]
              if policy.alternate_targets else primary_target)
    return RetryDecision(RetryAction.RETRY, target, now.astimezone(timezone.utc) + timedelta(seconds=policy.backoff_seconds), completed_attempts + 1)
