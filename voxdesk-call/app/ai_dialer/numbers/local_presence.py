"""Pure local-presence caller-ID choice; no geographic guesswork or I/O."""
from __future__ import annotations

from dataclasses import dataclass

from .pool_types import PoolNumber, validate_pool


@dataclass(frozen=True)
class PresenceChoice:
    number_id: str | None
    next_region_cursor: int
    source: str


def choose_local_presence(
    pool: tuple[PoolNumber, ...],
    *,
    contact_region: str | None,
    region_cursor: int,
    assigned_id: str | None = None,
) -> PresenceChoice:
    """Choose sticky, same-region rotation, default, or none, in that order.

    ``contact_region`` must already have been established by a reviewed region
    mapping. None means no verified matching region; there is no nearby-code
    fallback. The caller owns durable contact assignment and per-region cursor
    synchronization. The result is a proposal, not a provider authorization.
    """
    validate_pool(pool)
    if type(region_cursor) is not int or region_cursor < 0:
        raise ValueError("region_cursor must be a non-negative integer")
    if contact_region is not None and (not isinstance(contact_region, str) or not contact_region.strip()):
        raise ValueError("contact_region must be a non-empty string or None")
    if assigned_id is not None and (not isinstance(assigned_id, str) or not assigned_id.strip()):
        raise ValueError("assigned_id must be a non-empty string or None")
    eligible = tuple(item for item in pool if item.available)
    if assigned_id is not None and any(item.id == assigned_id for item in eligible):
        return PresenceChoice(assigned_id, region_cursor, "sticky")
    regional = tuple(item for item in eligible if contact_region is not None and item.region == contact_region)
    if regional:
        chosen = regional[region_cursor % len(regional)]
        return PresenceChoice(chosen.id, region_cursor + 1, "region")
    defaults = tuple(item for item in eligible if item.is_default)
    if defaults:
        return PresenceChoice(defaults[0].id, region_cursor, "default")
    return PresenceChoice(None, region_cursor, "none")
