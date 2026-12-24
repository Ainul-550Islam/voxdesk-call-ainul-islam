"""Batch pre-screening for a scoped list of persisted leads.

This is a performance-oriented snapshot, NOT dial authorization. Callers must
retain the authoritative immediate pre-dial DNC/consent check and handle every
exception by aborting and rolling back their transaction. The current evaluator
still scans tenant data and may observe multiple READ COMMITTED snapshots.
"""
from __future__ import annotations

import uuid
from collections.abc import Iterable, Iterator, Sequence
from typing import Any

from app.telephony import dnc
from app.telephony.phone import InvalidPhoneNumber


class LeadScreenError(ValueError):
    """A scope, input or evaluator result cannot be trusted."""


def _normalized(raw: str) -> str:
    try:
        return dnc.normalize_phone(raw)
    except InvalidPhoneNumber:
        return raw.strip()


def _groups(leads: Sequence[Any], page_size: int) -> Iterator[list[Any]]:
    """Keep each input string unique per group so explicit lead IDs stay distinct.

    The legacy batch API maps a raw input to exactly one lead ID. Splitting on a
    repeated raw number preserves the single-number explicit-lead semantics,
    even for blank or invalid legacy numbers. This can create many small groups
    for duplicate-heavy inputs; it is not an indexed or bounded-work solution.
    """
    group: list[Any] = []
    seen: set[str] = set()
    for lead in leads:
        raw = lead.phone or ""
        if group and (len(group) == page_size or raw in seen):
            yield group
            group, seen = [], set()
        group.append(lead)
        seen.add(raw)
    if group:
        yield group


async def screen_leads(
    session: Any,
    *,
    tenant_id: uuid.UUID,
    environment_id: uuid.UUID,
    leads: Iterable[Any],
    page_size: int = 500,
) -> dict[uuid.UUID, dnc.DncVerdict]:
    """Return one validated verdict per lead ID; no partial map on failure.

    Input leads must be persisted, unique and in the supplied tenant/environment.
    The evaluator receives their original phone strings and explicit lead IDs.
    Do not log inputs or results, which may contain personal information.
    """
    if not isinstance(tenant_id, uuid.UUID) or not isinstance(environment_id, uuid.UUID):
        raise LeadScreenError("tenant and environment UUIDs are required")
    if type(page_size) is not int or not 1 <= page_size <= 10_000:
        raise LeadScreenError("page_size must be between 1 and 10000")
    items = list(leads)
    ids: set[uuid.UUID] = set()
    for lead in items:
        if not isinstance(lead.id, uuid.UUID) or lead.id in ids:
            raise LeadScreenError("each lead must have a unique UUID")
        if lead.tenant_id != tenant_id or lead.environment_id != environment_id:
            raise LeadScreenError("lead scope does not match the requested scope")
        if lead.phone is not None and not isinstance(lead.phone, str):
            raise LeadScreenError("lead phone must be text or null")
        ids.add(lead.id)
    result: dict[uuid.UUID, dnc.DncVerdict] = {}
    for group in _groups(items, page_size):
        phones = [lead.phone or "" for lead in group]
        mapping = {raw: lead.id for raw, lead in zip(phones, group)}
        batch = await dnc.evaluate_dnc_many(
            session, tenant_id, phones, environment_id=environment_id, lead_ids=mapping
        )
        if not isinstance(batch, dict) or set(batch) != set(phones):
            raise LeadScreenError("DNC batch returned incomplete or unexpected keys")
        for raw, lead in zip(phones, group):
            verdict = batch[raw]
            if (not isinstance(verdict, dnc.DncVerdict)
                or type(verdict.blocked) is not bool
                or verdict.normalized_phone != _normalized(raw)
                or verdict.blocked != (verdict.reason is not None)
                or (verdict.reason is not None and (not isinstance(verdict.reason, str) or not verdict.reason))):
                raise LeadScreenError("DNC batch returned an invalid verdict")
            result[lead.id] = verdict
    return result
