"""Pure decisions for one AI Dialer sequence attempt.

This module performs no I/O, placement, billing, contact mutation or outcome
classification. Returned steps are proposals: an authorized orchestrator must
persist the decision atomically, enforce DNC and capacity, and fence stale
workers before any side effect. A double-dial step is not permission to bypass
those safety checks.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from enum import Enum
from typing import Callable

from .sequence_model import Destination, Node


class AttemptResult(str, Enum):
    ANSWERED = "answered"
    REPLIED = "replied"
    NO_ANSWER = "no_answer"
    BUSY = "busy"
    FAILED_DIAL = "failed_dial"
    VOICEMAIL = "voicemail"
    NO_REPLY = "no_reply"
    NOT_STARTED = "conversation_not_started"
    IVR = "ivr_reached"
    INVALID_NUMBER = "invalid_number"
    CARRIER_REJECT = "carrier_reject"
    DO_NOT_CONTACT = "do_not_contact"


class StepKind(str, Enum):
    DOUBLE_DIAL = "double_dial"
    RETRY = "retry"
    GOTO_NODE = "goto_node"
    END = "end"
    FAILED = "failed"
    EVALUATE_OUTCOMES = "evaluate_outcomes"
    EVALUATE_METRICS_ONLY = "evaluate_metrics_only"
    CALLBACK = "callback"
    DO_NOT_CALL = "do_not_call"


@dataclass(frozen=True)
class AttemptContext:
    """One persisted attempt snapshot; attempt_index is zero-based."""

    attempt_index: int
    started_at: datetime
    now: datetime
    dial_count: int = 1
    double_dial_enabled: bool = True
    voicemail_left: bool = False
    campaign_status: str = "running"
    manually_stopped: bool = False
    callback_requested: bool = False
    callback_at: datetime | None = None


@dataclass(frozen=True)
class NextStep:
    kind: StepKind
    at: datetime | None = None
    node_key: str | None = None
    reason: str | None = None


class DecisionError(ValueError):
    """The snapshot cannot be safely interpreted."""


def _aware(value: datetime, name: str) -> None:
    if not isinstance(value, datetime) or value.tzinfo is None or value.utcoffset() is None:
        raise DecisionError(f"{name} must be a timezone-aware datetime")


def _no_response(destination: Destination) -> NextStep:
    if destination.kind == "node" and isinstance(destination.node_key, str) and destination.node_key.strip():
        return NextStep(StepKind.GOTO_NODE, node_key=destination.node_key)
    if destination.kind == "end" and destination.node_key is None:
        return NextStep(StepKind.END, reason="No Response")
    raise DecisionError("No Response must end unsuccessfully or target a node")


def decide_next(
    context: AttemptContext,
    attempt_result: AttemptResult,
    node: Node,
    *,
    next_in_window: Callable[[datetime], datetime] | None = None,
) -> NextStep:
    """Decide the next step using a persisted attempt snapshot.

    ``next_in_window`` is required only for a callback without an explicit time.
    It must return the first permitted in-window datetime at or after the given
    threshold. This module verifies the threshold but cannot prove the supplied
    function's window logic. Explicit callback times bypass calling windows per
    the spec, but never bypass campaign, DNC, billing or safety enforcement in
    the orchestrator. ``EVALUATE_METRICS_ONLY`` requires the caller to route an
    unmatched IVR to the unanswered path, not to prompt classification.
    """
    if not isinstance(context, AttemptContext) or not isinstance(attempt_result, AttemptResult):
        raise DecisionError("typed context and attempt result are required")
    _aware(context.started_at, "started_at")
    _aware(context.now, "now")
    now_utc = context.now.astimezone(timezone.utc)
    started_utc = context.started_at.astimezone(timezone.utc)
    if started_utc > now_utc:
        raise DecisionError("attempt cannot start in the future")
    if type(context.attempt_index) is not int or not 0 <= context.attempt_index < len(node.attempts):
        raise DecisionError("attempt index is outside the node")
    if type(context.dial_count) is not int or context.dial_count not in (1, 2):
        raise DecisionError("dial_count must be one or two")
    if node.channel not in ("call", "sms"):
        raise DecisionError("invalid node channel")
    if node.channel == "sms" and context.dial_count != 1:
        raise DecisionError("SMS nodes do not double dial")
    if context.campaign_status not in ("running", "paused", "stopped"):
        raise DecisionError("unsupported campaign status for an in-flight attempt")
    if node.channel == "call" and attempt_result in (AttemptResult.REPLIED, AttemptResult.NO_REPLY):
        raise DecisionError("SMS result cannot be applied to a call node")
    if node.channel == "sms" and attempt_result in (
        AttemptResult.ANSWERED, AttemptResult.NO_ANSWER, AttemptResult.BUSY,
        AttemptResult.FAILED_DIAL, AttemptResult.VOICEMAIL, AttemptResult.IVR,
    ):
        raise DecisionError("call result cannot be applied to an SMS node")

    if attempt_result is AttemptResult.DO_NOT_CONTACT:
        return NextStep(StepKind.DO_NOT_CALL, reason="Do Not Call")
    if attempt_result is AttemptResult.INVALID_NUMBER:
        return NextStep(StepKind.FAILED, reason="Invalid phone number")
    if attempt_result is AttemptResult.CARRIER_REJECT:
        return NextStep(StepKind.FAILED, reason="Destination not allowed")
    if context.callback_requested:
        if context.callback_at is not None:
            _aware(context.callback_at, "callback_at")
            if context.callback_at.astimezone(timezone.utc) <= now_utc:
                raise DecisionError("explicit callback time must be in the future")
            return NextStep(StepKind.CALLBACK, at=context.callback_at)
        if next_in_window is None:
            raise DecisionError("callback without time requires next_in_window")
        threshold_utc = now_utc + timedelta(hours=24)
        threshold = threshold_utc.astimezone(context.now.tzinfo)
        candidate = next_in_window(threshold)
        _aware(candidate, "callback fallback")
        if candidate.astimezone(timezone.utc) < threshold_utc:
            raise DecisionError("callback fallback must be at least 24 hours later")
        return NextStep(StepKind.CALLBACK, at=candidate)
    if attempt_result in (AttemptResult.ANSWERED, AttemptResult.REPLIED):
        return NextStep(StepKind.EVALUATE_OUTCOMES)
    if attempt_result is AttemptResult.IVR:
        return NextStep(StepKind.EVALUATE_METRICS_ONLY)

    unanswered = {
        AttemptResult.NO_ANSWER, AttemptResult.BUSY, AttemptResult.FAILED_DIAL,
        AttemptResult.VOICEMAIL, AttemptResult.NO_REPLY, AttemptResult.NOT_STARTED,
    }
    if attempt_result not in unanswered:
        raise DecisionError("unsupported attempt result")
    if (node.channel == "call" and context.double_dial_enabled
            and context.dial_count == 1 and not context.voicemail_left
            and context.campaign_status == "running" and not context.manually_stopped):
        return NextStep(StepKind.DOUBLE_DIAL, at=context.now)
    next_index = context.attempt_index + 1
    if next_index < len(node.attempts):
        delay = node.attempts[next_index].delay_s
        if type(delay) is not int or delay < 0:
            raise DecisionError("next attempt delay must be a non-negative integer")
        retry_utc = started_utc + timedelta(seconds=delay)
        return NextStep(StepKind.RETRY, at=retry_utc.astimezone(context.started_at.tzinfo))
    return _no_response(node.no_response)
