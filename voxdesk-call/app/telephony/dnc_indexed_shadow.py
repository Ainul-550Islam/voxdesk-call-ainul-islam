"""Indexed batch DNC observations for *offline/shadow comparison only*.

This module MUST NOT authorize or place calls. A clean result can be false:
legacy-format DNC entries, NULL/stale Lead.phone_e164, direct SQL writers,
ambiguous legacy endpoints, RLS visibility and missing indexes can hide blocks.
No explicit lead_id override is supported. Existing evaluate_dnc remains the
only enforcement path until PART 22 is completed and independently verified.
"""
from __future__ import annotations

from dataclasses import dataclass, field
import re
import uuid

from sqlalchemy import and_, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.enterprise_models import CallPolicy, DncEntry
from app.db.models import Lead, LeadStatus
from app.leads.models import LeadConsent
from app.telephony.dnc import normalize_phone
from app.telephony.dnc_policy_matcher import PolicySnapshot, compile_policies
from app.telephony.phone import InvalidPhoneNumber


_E164 = re.compile(r"\+[1-9][0-9]{7,14}\Z", re.ASCII)


@dataclass(frozen=True)
class ShadowObservation:
    phone: str = field(repr=False)
    dnc_entry: bool
    lead_dnc: bool
    consent_denied: bool
    policy_blocked: bool

    @property
    def observed_block(self) -> bool:
        """Observation, not authorization; False can be an unsafe false negative."""
        return self.dnc_entry or self.lead_dnc or self.consent_denied or self.policy_blocked


async def observe_batch(db: AsyncSession, tenant_id: uuid.UUID, phones: list[str], *,
                        environment_id: uuid.UUID | None, agent_id: str | None = None,
                        max_matched_leads: int = 100_000) -> dict[str, ShadowObservation]:
    """Return keyed observations using four bounded query families, not verdicts.

    Keys are canonical E.164, deduplicated. No lead_id override. Caller must
    supply a tenant-scoped transaction and RLS context, and should compare with
    authoritative legacy behavior on a small synthetic or controlled sample.
    Results are sensitive; do not log keys or serialize them to customers.
    """
    if not isinstance(tenant_id, uuid.UUID) or (environment_id is not None and not isinstance(environment_id, uuid.UUID)):
        raise ValueError("invalid scope")
    if not isinstance(phones, list) or len(phones) > 10_000 or any(not isinstance(p, str) for p in phones):
        raise ValueError("phones must be a list of at most 10,000 strings")
    if agent_id is not None and not isinstance(agent_id, str):
        raise ValueError("agent must be a string or None")
    if type(max_matched_leads) is not int or not 1 <= max_matched_leads <= 100_000:
        raise ValueError("invalid matched-lead bound")
    canonical: list[str] = []
    for phone in phones:
        try:
            value = normalize_phone(phone)
        except InvalidPhoneNumber as exc:
            raise ValueError("invalid phone for shadow comparison") from exc
        if not _E164.fullmatch(value):
            raise ValueError("shadow comparison requires E.164 phone destinations")
        canonical.append(value)
    unique = list(dict.fromkeys(canonical))
    if not unique:
        return {}
    dnc_rows = (await db.execute(select(DncEntry.phone).where(DncEntry.tenant_id == tenant_id, DncEntry.phone.in_(unique)))).scalars().all()
    scope = [Lead.tenant_id == tenant_id, Lead.phone_e164.in_(unique)]
    if environment_id is not None:
        scope.append(Lead.environment_id == environment_id)
    matched_stmt = select(Lead.id.label("lead_id"), Lead.environment_id.label("environment_id"),
                          Lead.phone_e164.label("phone"), Lead.status.label("status")).where(*scope)
    leads = (await db.execute(matched_stmt.limit(max_matched_leads + 1))).all()
    if len(leads) > max_matched_leads:
        raise ValueError("matched-lead safety bound exceeded")
    lead_phones = {r.lead_id: r.phone for r in leads}
    lead_dnc = {r.phone for r in leads if r.status == LeadStatus.DNC}
    matched = matched_stmt.subquery("matched_leads")
    rank = func.row_number().over(partition_by=(LeadConsent.lead_id, LeadConsent.environment_id),
                                  order_by=LeadConsent.version.desc()).label("rank")
    consent_ranked = select(LeadConsent.lead_id, LeadConsent.decision, rank).join(
        matched, and_(LeadConsent.lead_id == matched.c.lead_id,
                      LeadConsent.environment_id == matched.c.environment_id),
    ).where(LeadConsent.tenant_id == tenant_id, LeadConsent.channel == "voice").subquery("latest_voice")
    denied_rows = (await db.execute(select(consent_ranked.c.lead_id).where(
        consent_ranked.c.rank == 1, consent_ranked.c.decision == "denied"))).scalars().all()
    denied = {lead_phones[lead_id] for lead_id in denied_rows if lead_id in lead_phones}
    policy_rows = (await db.execute(select(CallPolicy.agent_id, CallPolicy.config).where(
        CallPolicy.tenant_id == tenant_id, CallPolicy.policy_type == "dnc", CallPolicy.is_enabled.is_(True)))).all()
    policies = compile_policies((PolicySnapshot(r.agent_id, r.config) for r in policy_rows), agent_id=agent_id)
    entries = set(dnc_rows)
    return {phone: ShadowObservation(phone, phone in entries, phone in lead_dnc,
                                     phone in denied, policies.matches(phone)) for phone in unique}
