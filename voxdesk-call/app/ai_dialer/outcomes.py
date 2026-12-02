"""Offline outcome selection for a single dialer conversation.

This module does not send transcripts or perform database writes. An injected
classifier must enforce model configuration, privacy, timeouts and cost
recording. Field-update validation here is not a substitute for authorization,
transactional persistence, CRM synchronization or auto-enrollment hooks.
"""
from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
import math
import re
from typing import Any, Awaitable, Callable, Mapping, Sequence


_NUMBER = re.compile(r"[+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?\Z")
_MISSING = object()


@dataclass(frozen=True)
class MetricCondition:
    variable: str
    operator: str
    value: Any = None


@dataclass(frozen=True)
class OutcomeRule:
    id: str
    name: str
    kind: str
    metrics: tuple[MetricCondition, ...] = ()
    prompt: str | None = None


@dataclass(frozen=True)
class OutcomeDecision:
    id: str
    name: str
    source: str


class OutcomeConfigurationError(ValueError):
    """The rules or requested field updates are invalid."""


def _number(value: Any) -> Decimal | None:
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, float) and not math.isfinite(value):
        return None
    if not isinstance(value, (int, float, Decimal, str)):
        return None
    text = str(value).strip()
    if not _NUMBER.fullmatch(text):
        return None
    try:
        number = Decimal(text)
    except InvalidOperation:
        return None
    return number if number.is_finite() else None


def metric_matches(condition: MetricCondition, variables: Mapping[str, Any]) -> bool:
    """Compare one metric; missing values never satisfy comparison operators."""
    actual = variables.get(condition.variable, _MISSING)
    if condition.operator == "exists":
        return actual is not _MISSING and actual is not None
    if condition.operator == "not_exists":
        return actual is _MISSING or actual is None
    if actual is _MISSING or actual is None or condition.value is None:
        return False
    if condition.operator in ("=", "≠", "contains", "not_contains"):
        if not isinstance(actual, (str, int, float, bool)) or not isinstance(condition.value, (str, int, float, bool)):
            return False
        left = str(actual).casefold()
        right = str(condition.value).casefold()
        if condition.operator == "=":
            return left == right
        if condition.operator == "≠":
            return left != right
        if condition.operator == "contains":
            return right in left
        return right not in left
    if condition.operator in (">", "≥", "<", "≤"):
        left_num, right_num = _number(actual), _number(condition.value)
        if left_num is None or right_num is None:
            return False
        if condition.operator == ">":
            return left_num > right_num
        if condition.operator == "≥":
            return left_num >= right_num
        if condition.operator == "<":
            return left_num < right_num
        return left_num <= right_num
    raise OutcomeConfigurationError(f"unsupported metric operator: {condition.operator}")


def _validate_rules(rules: Sequence[OutcomeRule]) -> None:
    identifiers: set[str] = set()
    for rule in rules:
        if (not isinstance(rule, OutcomeRule) or not isinstance(rule.id, str)
                or not rule.id.strip() or not isinstance(rule.name, str) or not rule.name.strip()):
            raise OutcomeConfigurationError("each outcome needs a non-empty id and name")
        if rule.id in identifiers:
            raise OutcomeConfigurationError(f"duplicate outcome id: {rule.id}")
        identifiers.add(rule.id)
        if rule.kind == "metrics":
            if not rule.metrics:
                raise OutcomeConfigurationError("metrics outcome needs at least one condition")
            for condition in rule.metrics:
                if (not isinstance(condition, MetricCondition)
                        or not isinstance(condition.variable, str) or not condition.variable.strip()):
                    raise OutcomeConfigurationError("metric condition needs a variable")
                if condition.operator not in ("=", "≠", ">", "≥", "<", "≤", "contains", "not_contains", "exists", "not_exists"):
                    raise OutcomeConfigurationError("unknown metric operator")
        elif rule.kind == "prompt":
            if not isinstance(rule.prompt, str) or not rule.prompt.strip():
                raise OutcomeConfigurationError("prompt outcome needs instructions")
        else:
            raise OutcomeConfigurationError("outcome kind must be metrics or prompt")


async def evaluate(
    node_outcomes: Sequence[OutcomeRule],
    global_outcomes: Sequence[OutcomeRule],
    variables: Mapping[str, Any],
    transcript: Sequence[str],
    *,
    classifier: Callable[[tuple[OutcomeRule, ...], tuple[str, ...]], Awaitable[str | None]] | None = None,
    redact: Callable[[str], str] | None = None,
    do_not_contact: bool = False,
    ivr_reached: bool = False,
) -> OutcomeDecision:
    """Select metrics first, then one prompt classifier call, otherwise Other.

    Conditions within one metrics outcome are ANDed. Node outcomes precede
    global outcomes within each kind. For IVR, only metrics run and an
    unmatched result is ``unanswered``. The callback/classifier must not be
    used to reverse the do-not-contact decision. Prompt input is the last 100
    transcript entries after the injected redactor. If classifier/redactor is
    missing, fails, or returns an unknown ID, choose Other; never invent a
    successful classifier result. Cancellation is not swallowed.
    """
    if do_not_contact:
        return OutcomeDecision("do_not_call", "Do Not Call", "do_not_contact")
    if not isinstance(variables, Mapping):
        raise OutcomeConfigurationError("variables must be a mapping")
    if isinstance(transcript, (str, bytes)) or not all(isinstance(x, str) for x in transcript):
        raise OutcomeConfigurationError("transcript must contain text entries")
    rules = tuple(node_outcomes) + tuple(global_outcomes)
    _validate_rules(rules)
    for rule in rules:
        if rule.kind == "metrics" and all(metric_matches(item, variables) for item in rule.metrics):
            return OutcomeDecision(rule.id, rule.name, "metrics")
    if ivr_reached:
        return OutcomeDecision("unanswered", "Unanswered", "ivr")
    prompts = tuple(rule for rule in rules if rule.kind == "prompt")
    if prompts and classifier is not None and redact is not None:
        try:
            redacted = tuple(redact(item) for item in transcript[-100:])
            if not all(isinstance(item, str) for item in redacted):
                raise OutcomeConfigurationError("redactor returned a non-string")
            chosen = await classifier(prompts, redacted)
            for rule in prompts:
                if chosen == rule.id:
                    return OutcomeDecision(rule.id, rule.name, "prompt")
        except Exception:
            # A classification failure is not a reason to invent an outcome.
            pass
    return OutcomeDecision("other", "Other", "fallback")


def validate_contact_updates(updates: Mapping[str, Any], allowed_fields: set[str]) -> dict[str, Any]:
    """Validate a proposed fixed-value update; return a copy without writing."""
    if not isinstance(updates, Mapping) or not isinstance(allowed_fields, set):
        raise OutcomeConfigurationError("updates and allowed_fields have invalid types")
    result: dict[str, Any] = {}
    for name, value in updates.items():
        if not isinstance(name, str) or not name or name not in allowed_fields:
            raise OutcomeConfigurationError("unknown or disallowed contact field")
        normalized = name.casefold()
        if "phone" in normalized or "memory" in normalized:
            raise OutcomeConfigurationError("phone and memory fields are not writable by outcomes")
        result[name] = value
    return result
