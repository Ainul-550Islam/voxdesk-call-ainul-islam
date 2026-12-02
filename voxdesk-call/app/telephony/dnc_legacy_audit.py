"""Aggregate-only legacy DNC phone normalization audit for one tenant.

This read-only audit does not rewrite rows, resolve collisions, acquire a write
barrier or authorize cutover. The caller must set RLS and tenant scope and
protect the database snapshot. Never log raw rows or the temporary digest map.
"""
from __future__ import annotations

from collections import Counter
from dataclasses import dataclass
import hashlib
import re
import uuid

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.enterprise_models import DncEntry
from app.telephony.dnc import normalize_phone
from app.telephony.phone import InvalidPhoneNumber


_E164 = re.compile(r"\+[1-9][0-9]{7,14}\Z", re.ASCII)


@dataclass(frozen=True)
class LegacyAudit:
    rows: int
    noncanonical: int
    invalid_or_endpoint: int
    collision_groups: int
    colliding_rows: int
    cutover_authorized: bool = False


async def audit_tenant(db: AsyncSession, tenant_id: uuid.UUID, *, max_rows: int = 1_000_000) -> LegacyAudit:
    """Audit a bounded tenant snapshot; never return phone or row identifiers.

    One bounded database query and an in-memory digest counter are used.
    Collisions mean multiple raw records normalize to the same number; the
    function does not select winners or merge reasons. Incomplete RLS or
    concurrent writers can invalidate the count, including a zero count.
    """
    if not isinstance(tenant_id, uuid.UUID) or type(max_rows) is not int or not 1 <= max_rows <= 1_000_000:
        raise ValueError("tenant UUID and bounded row limit required")
    raw = (await db.execute(select(DncEntry.phone).where(DncEntry.tenant_id == tenant_id).limit(max_rows + 1))).scalars().all()
    if len(raw) > max_rows:
        raise ValueError("DNC tenant audit row limit exceeded")
    normalized_counts: Counter[bytes] = Counter()
    noncanonical = invalid = 0
    for phone in raw:
        try:
            normalized = normalize_phone(phone)
        except InvalidPhoneNumber:
            invalid += 1
            continue
        if not _E164.fullmatch(normalized):
            invalid += 1
            continue
        if normalized != phone:
            noncanonical += 1
        normalized_counts[hashlib.sha256(normalized.encode("ascii")).digest()] += 1
    groups = [n for n in normalized_counts.values() if n > 1]
    return LegacyAudit(len(raw), noncanonical, invalid, len(groups), sum(groups))
