"""Pure preflight planner for legacy DNC phone normalization.

NOT a migration: it issues no SQL, acquires no locks, creates no index and
never enables indexed-only enforcement. A real cutover requires an atomic
write freeze or synchronized dual-write, full-table keyset backfill, verified
RLS and tenant scoping, collision resolution and independent database checks.
Do not log the returned plan: it contains normalized personal phone numbers.
"""
from __future__ import annotations

from dataclasses import dataclass, field
import re
from typing import Callable, Iterable
import uuid


_E164 = re.compile(r"\+[1-9][0-9]{7,14}\Z", re.ASCII)


@dataclass(frozen=True)
class LegacyDncRow:
    row_id: uuid.UUID
    tenant_id: uuid.UUID
    phone: str = field(repr=False)


@dataclass(frozen=True)
class PlannedUpdate:
    row_id: uuid.UUID
    tenant_id: uuid.UUID
    phone_e164: str = field(repr=False)


@dataclass(frozen=True)
class Collision:
    tenant_id: uuid.UUID
    phone_e164: str = field(repr=False)
    row_ids: tuple[uuid.UUID, ...]


@dataclass(frozen=True)
class BackfillPlan:
    updates: tuple[PlannedUpdate, ...]
    invalid_row_ids: tuple[uuid.UUID, ...]
    collisions: tuple[Collision, ...]

    @property
    def batch_has_no_known_blockers(self) -> bool:
        """Only describes this input batch, not global cutover readiness."""
        return not self.invalid_row_ids and not self.collisions


def plan_dnc_backfill(rows: Iterable[LegacyDncRow], *, normalize: Callable[[str], str],
                      invalid_exception: type[Exception], max_rows: int = 5000) -> BackfillPlan:
    """Normalize a batch and identify within-batch same-tenant collisions.

    Normalize must be the same trusted normalizer as the DNC evaluator. Only
    the specified invalid-number exception is caught; unexpected exceptions
    propagate. Collisions with rows outside this batch are invisible and must
    be checked globally in the database. Never automatically merge reasons.
    """
    if not callable(normalize) or not isinstance(invalid_exception, type) or not issubclass(invalid_exception, Exception):
        raise ValueError("normalizer and its invalid-number exception required")
    if type(max_rows) is not int or not 1 <= max_rows <= 5000:
        raise ValueError("max_rows must be 1..5000")
    updates: list[PlannedUpdate] = []
    invalid: list[uuid.UUID] = []
    groups: dict[tuple[uuid.UUID, str], list[uuid.UUID]] = {}
    seen: set[uuid.UUID] = set()
    for count, row in enumerate(rows, 1):
        if count > max_rows:
            raise ValueError("batch exceeds row limit")
        if (not isinstance(row, LegacyDncRow) or not isinstance(row.row_id, uuid.UUID)
                or not isinstance(row.tenant_id, uuid.UUID) or not isinstance(row.phone, str)):
            raise ValueError("invalid legacy row")
        if row.row_id in seen:
            raise ValueError("duplicate row id")
        seen.add(row.row_id)
        try:
            normalized = normalize(row.phone)
        except invalid_exception:
            invalid.append(row.row_id)
            continue
        # The app normalizer also accepts sip: and client: endpoints. Those
        # cannot populate an E.164-only DNC index and require manual review.
        if not isinstance(normalized, str) or not _E164.fullmatch(normalized):
            invalid.append(row.row_id)
            continue
        groups.setdefault((row.tenant_id, normalized), []).append(row.row_id)
        if row.phone != normalized:
            updates.append(PlannedUpdate(row.row_id, row.tenant_id, normalized))
    collisions = tuple(Collision(tenant, phone, tuple(ids)) for (tenant, phone), ids in groups.items() if len(ids) > 1)
    return BackfillPlan(tuple(updates), tuple(invalid), collisions)
