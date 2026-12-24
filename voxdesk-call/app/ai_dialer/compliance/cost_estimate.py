"""Screening-cost arithmetic based on explicit operator-supplied inputs.

Estimates are not provider quotes, invoices, spend caps or legal advice.
"""
from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from types import MappingProxyType
from typing import Mapping


@dataclass(frozen=True)
class ScreeningCost:
    by_check: Mapping[str, Decimal]
    total_usd: Decimal


def screening_cost(
    *,
    counts: Mapping[str, int],
    prices_usd: Mapping[str, object],
) -> ScreeningCost:
    """Calculate each named screen using an explicit count and unit price.

    Callers must establish jurisdiction, duplicate handling, actual billing
    rules, retries and caps. Internal DNC is always priced zero; a missing
    external price is an error, never an assumed free provider screen.
    """
    if not isinstance(counts, Mapping) or not isinstance(prices_usd, Mapping):
        raise ValueError("counts and prices_usd must be mappings")
    if any(not isinstance(name, str) or not name.strip() for name in counts):
        raise ValueError("check names must be non-empty strings")
    if set(prices_usd) - set(counts):
        raise ValueError("prices contain an unrequested check")
    costs: dict[str, Decimal] = {}
    for name in sorted(counts):
        count = counts[name]
        if not isinstance(name, str) or not name.strip() or type(count) is not int or count < 0:
            raise ValueError("check names and counts are invalid")
        if name == "internal_dnc":
            if name in prices_usd and _price(prices_usd[name]) != 0:
                raise ValueError("internal DNC has zero screening price")
            price = Decimal(0)
        else:
            if name not in prices_usd:
                raise ValueError(f"price missing for {name}")
            price = _price(prices_usd[name])
        costs[name] = Decimal(count) * price
    return ScreeningCost(MappingProxyType(costs), sum(costs.values(), Decimal(0)))


def _price(value: object) -> Decimal:
    if isinstance(value, bool) or not isinstance(value, (str, int, float, Decimal)):
        raise ValueError("price must be a finite non-negative number")
    try:
        result = Decimal(str(value))
    except InvalidOperation as exc:
        raise ValueError("price must be a finite non-negative number") from exc
    if not result.is_finite() or result < 0:
        raise ValueError("price must be a finite non-negative number")
    return result
