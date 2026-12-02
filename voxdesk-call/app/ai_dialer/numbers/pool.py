"""Offline number-pool validation; no provisioning or authorization.

Values are untrusted snapshots. A real service must lock campaign and pool
rows, check tenant/environment ownership, validate destination jurisdictions,
use authoritative provider capabilities, and enforce constraints before any
purchase or outbound call. This file does not implement CRUD or a cache.
"""
from __future__ import annotations

from dataclasses import dataclass
from enum import Enum


class NumberRole(str, Enum):
    OWNED = "owned"
    PLANNED = "planned"


@dataclass(frozen=True)
class NumberItem:
    id: str
    role: NumberRole
    country: str
    kind: str
    provider: str
    quantity: int = 1
    sms_enabled: bool = False
    is_default: bool = False

    def __post_init__(self) -> None:
        if not isinstance(self.id, str) or not self.id.strip() or type(self.role) is not NumberRole:
            raise ValueError("number id and typed role required")
        if self.country not in {"US", "CA"} or self.kind not in {"local", "normal", "toll_free"}:
            raise ValueError("unsupported country or number kind")
        if self.provider not in {"twilio", "telnyx"}:
            raise ValueError("unsupported provider")
        if type(self.quantity) is not int or not 1 <= self.quantity <= 500:
            raise ValueError("quantity must be 1..500")
        if self.role is NumberRole.OWNED and self.quantity != 1:
            raise ValueError("owned number represents exactly one number")
        if type(self.sms_enabled) is not bool or type(self.is_default) is not bool:
            raise ValueError("number flags must be booleans")
        if self.is_default and self.role is NumberRole.PLANNED:
            raise ValueError("unowned planned number cannot be a current default")


@dataclass(frozen=True)
class PoolIssue:
    code: str
    message: str


def validate_pool(items: tuple[NumberItem, ...], *, has_sms_node: bool,
                  destinations_include_canada: bool) -> PoolIssue | None:
    """Return a deterministic first known problem, not permission to dial."""
    if not isinstance(items, tuple) or any(not isinstance(x, NumberItem) for x in items):
        raise ValueError("items must be a tuple of NumberItem")
    if type(has_sms_node) is not bool or type(destinations_include_canada) is not bool:
        raise ValueError("flags must be booleans")
    if len({x.id for x in items}) != len(items):
        return PoolIssue("duplicate_number", "Duplicate number in pool")
    if not items:
        return PoolIssue("pool_empty", "At least one number is required")
    if sum(x.quantity for x in items) > 500:
        return PoolIssue("pool_limit", "At most 500 numbers are allowed")
    if sum(x.is_default for x in items) != 1:
        return PoolIssue("default_number", "Exactly one owned default number is required")
    for item in items:
        if item.role is NumberRole.PLANNED and item.provider == "telnyx" and (item.country != "US" or item.kind != "local"):
            return PoolIssue("telnyx_purchase_unsupported", "Telnyx planned purchases must be US local numbers")
    if destinations_include_canada and any(x.kind == "toll_free" for x in items):
        return PoolIssue("toll_free_canada", "A pool dialing Canada cannot contain toll-free numbers")
    if has_sms_node:
        if any(x.role is NumberRole.PLANNED for x in items):
            return PoolIssue("sms_planned_purchase", "SMS pools cannot contain planned purchases")
        if any(not x.sms_enabled for x in items):
            return PoolIssue("sms_unsupported", "Every pool number must support SMS")
    return None


def validate_removal(remaining: tuple[NumberItem, ...], *, has_sms_node: bool,
                     destinations_include_canada: bool) -> PoolIssue | None:
    """Validate a proposed post-removal snapshot; no atomic mutation occurs."""
    return validate_pool(remaining, has_sms_node=has_sms_node, destinations_include_canada=destinations_include_canada)
