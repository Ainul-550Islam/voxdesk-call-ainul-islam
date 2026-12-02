"""Explicit-input campaign estimates; not a bill cap or capacity guarantee."""
from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal, InvalidOperation, ROUND_CEILING


@dataclass(frozen=True)
class Estimate:
    calls_per_hour: Decimal
    duration_seconds: int | None
    estimated_cost_usd: Decimal


def _decimal(value: object, name: str) -> Decimal:
    if isinstance(value, bool) or not isinstance(value, (int, float, str, Decimal)):
        raise ValueError(f"{name} must be a finite number")
    try:
        result = Decimal(str(value))
    except InvalidOperation as exc:
        raise ValueError(f"{name} must be a finite number") from exc
    if not result.is_finite():
        raise ValueError(f"{name} must be a finite number")
    return result


def estimate(
    *,
    first_node_is_call: bool,
    first_node_has_agent: bool,
    contacts: int,
    concurrency: int,
    provider_cps: object,
    answer_rate: object,
    avg_answered_minutes: object,
    avg_unanswered_minutes: object,
    agent_price_per_minute: object,
    telephony_price_per_minute: object,
) -> Estimate | None:
    """Estimate initial attempts only, not retries, SMS, taxes or fixed fees.

    All prices and durations are explicit to avoid inventing provider charges.
    Average unanswered duration is included in occupancy and telephony cost.
    A zero-capacity positive workload has unknown duration, represented by None.
    """
    if type(first_node_is_call) is not bool or type(first_node_has_agent) is not bool:
        raise ValueError("node flags must be booleans")
    if not first_node_is_call or not first_node_has_agent:
        return None
    if type(contacts) is not int or contacts < 0 or type(concurrency) is not int or concurrency < 0:
        raise ValueError("contacts and concurrency must be non-negative integers")
    cps = _decimal(provider_cps, "provider_cps")
    rate = _decimal(answer_rate, "answer_rate")
    answered = _decimal(avg_answered_minutes, "avg_answered_minutes")
    unanswered = _decimal(avg_unanswered_minutes, "avg_unanswered_minutes")
    agent_price = _decimal(agent_price_per_minute, "agent_price_per_minute")
    telephony_price = _decimal(telephony_price_per_minute, "telephony_price_per_minute")
    if cps < 0 or not Decimal(0) <= rate <= Decimal(1):
        raise ValueError("provider_cps and answer_rate are outside their ranges")
    if answered <= 0 or unanswered <= 0 or agent_price < 0 or telephony_price < 0:
        raise ValueError("durations must be positive and prices non-negative")
    occupied_minutes = rate * answered + (Decimal(1) - rate) * unanswered
    cps_bound = cps * Decimal(3600)
    concurrency_bound = Decimal(concurrency) * Decimal(60) / occupied_minutes
    capacity = min(cps_bound, concurrency_bound)
    if contacts == 0:
        duration_seconds: int | None = 0
    elif capacity == 0:
        duration_seconds = None
    else:
        duration_seconds = int((Decimal(contacts) * Decimal(3600) / capacity).to_integral_value(rounding=ROUND_CEILING))
    cost = Decimal(contacts) * (rate * answered * agent_price + occupied_minutes * telephony_price)
    return Estimate(capacity, duration_seconds, cost)
