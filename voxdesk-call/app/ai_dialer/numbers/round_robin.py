"""Pure round-robin caller-ID choice; persistence is intentionally external."""
from __future__ import annotations

from dataclasses import dataclass

from .pool_types import PoolNumber, validate_pool


@dataclass(frozen=True)
class Rotation:
    number_id: str | None
    next_cursor: int
    sticky: bool


def choose_round_robin(
    pool: tuple[PoolNumber, ...],
    *,
    cursor: int,
    assigned_id: str | None = None,
) -> Rotation:
    """Keep an eligible assigned ID; otherwise rotate eligible pool entries.

    The cursor is a non-negative monotonic integer maintained by the caller;
    sticky choices and an empty eligible pool do not consume a position.
    Selection and storage of the contact assignment and cursor must be atomic
    in a real deployment. This function does not perform a reservation.
    """
    validate_pool(pool)
    if type(cursor) is not int or cursor < 0:
        raise ValueError("cursor must be a non-negative integer")
    if assigned_id is not None and (not isinstance(assigned_id, str) or not assigned_id.strip()):
        raise ValueError("assigned_id must be a non-empty string or None")
    eligible = tuple(item for item in pool if item.available)
    if assigned_id is not None and any(item.id == assigned_id for item in eligible):
        return Rotation(assigned_id, cursor, True)
    if not eligible:
        return Rotation(None, cursor, False)
    return Rotation(eligible[cursor % len(eligible)].id, cursor + 1, False)
