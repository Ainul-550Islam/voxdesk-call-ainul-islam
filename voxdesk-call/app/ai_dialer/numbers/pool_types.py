"""Small immutable input types shared by offline number-selection helpers."""
from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class PoolNumber:
    """A pre-authorized number reference; eligibility is checked by the caller.

    ``available`` represents a snapshot, not a reservation. The integration
    layer must recheck ownership, tenant/environment, provider status,
    destination rules and quarantine atomically before a real call.
    """

    id: str
    region: str | None = None
    available: bool = True
    is_default: bool = False

    def __post_init__(self) -> None:
        if not isinstance(self.id, str) or not self.id.strip():
            raise ValueError("number id must be a non-empty string")
        if self.region is not None and (not isinstance(self.region, str) or not self.region.strip()):
            raise ValueError("region must be a non-empty string or None")
        if type(self.available) is not bool or type(self.is_default) is not bool:
            raise ValueError("available and is_default must be booleans")


def validate_pool(pool: tuple[PoolNumber, ...]) -> None:
    if not isinstance(pool, tuple) or any(not isinstance(item, PoolNumber) for item in pool):
        raise ValueError("pool must be a tuple of PoolNumber values")
    identifiers = [item.id for item in pool]
    if len(identifiers) != len(set(identifiers)):
        raise ValueError("pool contains duplicate number IDs")
    if sum(item.is_default for item in pool) > 1:
        raise ValueError("pool contains more than one default number")
