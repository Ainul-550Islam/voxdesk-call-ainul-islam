"""Pure, non-purchasing per-region number suggestions."""
from __future__ import annotations

from dataclasses import dataclass
from typing import Mapping


@dataclass(frozen=True)
class RegionDemand:
    region: str
    country: str
    area_code: str
    contacts: int


@dataclass(frozen=True)
class PurchaseSuggestion:
    region: str
    country: str
    area_code: str
    quantity: int
    provider: str
    kind: str = "local"


def suggested_count(contacts: int) -> int:
    """Suggest at least one number and one more per started 50 contacts."""
    if type(contacts) is not int or contacts < 0:
        raise ValueError("contacts must be a non-negative integer")
    return max(1, (contacts + 49) // 50)


def auto_fill(
    demands: tuple[RegionDemand, ...],
    *,
    provider: str,
    already_owned_and_planned: int = 0,
    existing_by_region: Mapping[str, int] | None = None,
    max_numbers: int = 500,
) -> tuple[PurchaseSuggestion, ...]:
    """Build a plan only; never buy or reserve a number.

    Regions with no contacts are omitted. Counts in existing_by_region are
    subtracted from suggested totals. The caller must ensure these counts are
    included in already_owned_and_planned and validate the source area-code
    mapping, purchase permissions, payment method and provider availability.
    """
    if not isinstance(demands, tuple) or any(not isinstance(x, RegionDemand) for x in demands):
        raise ValueError("demands must be a tuple of RegionDemand values")
    if provider not in ("twilio", "telnyx"):
        raise ValueError("provider must be twilio or telnyx")
    if type(max_numbers) is not int or not 1 <= max_numbers <= 500:
        raise ValueError("max_numbers must be an integer from 1 to 500")
    if type(already_owned_and_planned) is not int or not 0 <= already_owned_and_planned <= max_numbers:
        raise ValueError("invalid existing pool count")
    existing = {} if existing_by_region is None else dict(existing_by_region)
    if any(not isinstance(k, str) or not k.strip() or type(v) is not int or v < 0 for k, v in existing.items()):
        raise ValueError("existing region counts must be non-negative integers")
    if sum(existing.values()) > already_owned_and_planned:
        raise ValueError("region counts exceed the total existing pool count")
    seen: set[str] = set()
    plan: list[PurchaseSuggestion] = []
    for demand in demands:
        if not isinstance(demand.region, str) or not demand.region.strip() or demand.region in seen:
            raise ValueError("region must be non-empty and unique")
        seen.add(demand.region)
        if demand.country not in ("US", "CA"):
            raise ValueError("purchase suggestions support only US or CA")
        if provider == "telnyx" and demand.country != "US":
            raise ValueError("Telnyx purchase suggestions support US local numbers only")
        if not isinstance(demand.area_code, str) or len(demand.area_code) != 3 or not demand.area_code.isascii() or not demand.area_code.isdigit():
            raise ValueError("area code must contain three ASCII digits")
        if type(demand.contacts) is not int or demand.contacts < 0:
            raise ValueError("contacts must be a non-negative integer")
        if demand.contacts == 0:
            continue
        quantity = max(0, suggested_count(demand.contacts) - existing.get(demand.region, 0))
        if quantity:
            plan.append(PurchaseSuggestion(demand.region, demand.country, demand.area_code, quantity, provider))
    if already_owned_and_planned + sum(item.quantity for item in plan) > max_numbers:
        raise ValueError("suggested plan exceeds the campaign number cap")
    return tuple(plan)
