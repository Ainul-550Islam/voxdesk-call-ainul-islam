"""Batch the current DNC rules while retaining legacy-format safety scans.

This is a transitional implementation: it scans tenant DNC entries, leads and
policies once per batch, so it does NOT meet PART 22's indexed complexity or
scale target. It is not wired into outbound paths. Like the old evaluator, it
requires a tenant-scoped, RLS-configured session and a fresh check at dispatch;
it cannot revoke already-running sends or prove legal permission to call.
"""
from __future__ import annotations

import uuid
from typing import Mapping

from sqlalchemy import and_, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.enterprise_models import CallPolicy, DncEntry
from app.db.models import Lead, LeadStatus
from app.leads.models import LeadConsent
from app.telephony.dnc import DncVerdict, normalize_phone
from app.telephony.dnc_policy_matcher import PolicySnapshot, compile_policies
from app.telephony.phone import InvalidPhoneNumber


class DncBatchLimitExceeded(RuntimeError):
    """Do not treat an incomplete batch as permission to call."""


def _normalize_input(phone: str) -> str:
    try:
        return normalize_phone(phone)
    except InvalidPhoneNumber:
        return phone.strip()


async def evaluate_legacy_batch(
    db: AsyncSession, tenant_id: uuid.UUID, phones: list[str], *,
    environment_id: uuid.UUID | None = None, agent_id: str | None = None,
    lead_ids: Mapping[str, uuid.UUID] | None = None, max_rows: int = 250_000,
) -> dict[str, DncVerdict]:
    """Evaluate a batch; dictionary keys are the original input strings.

    Optional lead_ids map original input strings to explicit in-scope lead IDs,
    preserving the legacy single-call override even if the lead phone differs.
    Limits raise instead of returning a partial result. The supplied session must
    already be properly tenant/environment scoped; RLS behavior is not proven.
    The four queries execute at the caller's transaction isolation level, so
    READ COMMITTED does not yield a single atomic snapshot under concurrent
    writes. Caller must recheck at actual dispatch and handle DB errors as
    failures, never as PASS. Raw results include PII and must not be logged.
    """
    if not isinstance(tenant_id, uuid.UUID) or (environment_id is not None and not isinstance(environment_id, uuid.UUID)):
        raise ValueError("invalid tenant or environment")
    if not isinstance(phones, list) or len(phones) > 10_000 or any(not isinstance(p, str) for p in phones):
        raise ValueError("phones must be a list of at most 10,000 strings")
    if agent_id is not None and not isinstance(agent_id, str):
        raise ValueError("agent_id must be text or None")
    if type(max_rows) is not int or not 1 <= max_rows <= 1_000_000:
        raise ValueError("max_rows must be 1..1,000,000")
    if lead_ids is None:
        lead_ids = {}
    phone_set = set(phones)
    if not isinstance(lead_ids, Mapping) or any(k not in phone_set or not isinstance(v, uuid.UUID) for k, v in lead_ids.items()):
        raise ValueError("lead_ids must map input phones to UUIDs")
    if not phones:
        return {}
    normalized = {phone: _normalize_input(phone) for phone in phones}

    entries = (await db.execute(select(DncEntry).where(DncEntry.tenant_id == tenant_id).limit(max_rows + 1))).scalars().all()
    if len(entries) > max_rows:
        raise DncBatchLimitExceeded("DNC rows exceed configured batch bound")
    exact: dict[str, DncEntry] = {}
    fallback: dict[str, DncEntry] = {}
    for entry in entries:
        exact.setdefault(entry.phone, entry)
        try:
            canonical = normalize_phone(entry.phone)
        except InvalidPhoneNumber:
            continue
        fallback.setdefault(canonical, entry)

    lead_scope = [Lead.tenant_id == tenant_id]
    if environment_id is not None:
        lead_scope.append(Lead.environment_id == environment_id)
    leads = (await db.execute(select(Lead).where(*lead_scope).limit(max_rows + 1))).scalars().all()
    if len(leads) > max_rows:
        raise DncBatchLimitExceeded("lead rows exceed configured batch bound")
    by_id = {lead.id: lead for lead in leads}

    scoped_leads = select(Lead.id.label("id"), Lead.environment_id.label("env")).where(*lead_scope).subquery("scoped_leads")
    rank = func.row_number().over(partition_by=(LeadConsent.lead_id, LeadConsent.environment_id),
                                  order_by=LeadConsent.version.desc()).label("rank")
    latest = select(LeadConsent.lead_id, LeadConsent.decision, rank).join(
        scoped_leads, and_(LeadConsent.lead_id == scoped_leads.c.id, LeadConsent.environment_id == scoped_leads.c.env),
    ).where(LeadConsent.tenant_id == tenant_id, LeadConsent.channel == "voice").subquery("voice_rank")
    denied = (await db.execute(select(latest.c.lead_id).where(latest.c.rank == 1, latest.c.decision == "denied").limit(max_rows + 1))).scalars().all()
    if len(denied) > max_rows:
        raise DncBatchLimitExceeded("consent rows exceed configured batch bound")
    denied_ids = set(denied)
    by_phone: dict[str, tuple[bool, bool]] = {}
    for lead in leads:
        key = _normalize_input(lead.phone or "")
        old_dnc, old_denied = by_phone.get(key, (False, False))
        by_phone[key] = (old_dnc or lead.status == LeadStatus.DNC, old_denied or lead.id in denied_ids)

    policies = (await db.execute(select(CallPolicy).where(CallPolicy.tenant_id == tenant_id,
                CallPolicy.policy_type == "dnc", CallPolicy.is_enabled.is_(True)).limit(max_rows + 1))).scalars().all()
    if len(policies) > max_rows:
        raise DncBatchLimitExceeded("policy rows exceed configured batch bound")
    matcher = compile_policies((PolicySnapshot(p.agent_id, p.config) for p in policies), agent_id=agent_id)
    results: dict[str, DncVerdict] = {}
    for raw, norm in normalized.items():
        entry = exact.get(norm)
        if entry is None and norm:
            entry = fallback.get(norm)
        lead_dnc, consent_denied = by_phone.get(norm, (False, False)) if norm else (False, False)
        explicit_id = lead_ids.get(raw)
        explicit = by_id.get(explicit_id)
        if explicit is not None:
            lead_dnc = lead_dnc or explicit.status == LeadStatus.DNC
            consent_denied = consent_denied or explicit.id in denied_ids
        policy_blocked = matcher.matches(norm)
        reason = (f"dnc_entry:{entry.reason or 'listed'}" if entry is not None else
                  "lead_dnc" if lead_dnc else "consent_denied" if consent_denied else
                  "dnc_policy" if policy_blocked else None)
        results[raw] = DncVerdict(blocked=reason is not None, reason=reason, normalized_phone=norm,
                                  dnc_entry=entry.as_dict() if entry else None, lead_dnc=lead_dnc,
                                  consent_denied=consent_denied, policy_blocked=policy_blocked)
    return results
