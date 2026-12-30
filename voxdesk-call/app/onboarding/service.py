"""P18 onboarding service: create a draft, read the site, approve, publish.

Every write is tenant-scoped and audited. Publishing writes only facts an owner
approved, and only those that carry a source URL and a verbatim quote.
"""

from __future__ import annotations

import uuid
from datetime import datetime, timezone

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth.service import record_audit
from app.db.models import AuditAction, Tenant
from app.db.onboarding_models import SiteSetupDraft
from app.jobs.queue import enqueue
from app.jobs.types import JobType
from app.onboarding.site_setup import Fact, Fetcher, SiteSetupError, check_site_url, fetch_page, publishable, read_site

#: Knowledge-base key for each fact kind. ``service_price`` collects into one list.
KB_KEY = {
    "business_name": "business_name",
    "phone": "phone",
    "address": "address",
    "opening_hours": "opening_hours",
    "price_range": "price_range",
}


class SiteSetupRefused(ValueError):
    """A write was refused: wrong state, bad selection, or no such draft."""


def _now() -> datetime:
    return datetime.now(timezone.utc)


async def _draft_for(session: AsyncSession, tenant_id: uuid.UUID, draft_id: uuid.UUID) -> SiteSetupDraft:
    draft = (
        await session.execute(
            select(SiteSetupDraft).where(
                SiteSetupDraft.id == draft_id, SiteSetupDraft.tenant_id == tenant_id
            )
        )
    ).scalar_one_or_none()
    if draft is None:
        raise SiteSetupRefused("draft not found")
    return draft


async def create_draft(
    session: AsyncSession,
    *,
    tenant_id: uuid.UUID,
    url: str,
    actor_user_id: uuid.UUID | None,
) -> SiteSetupDraft:
    """Validate the URL, store a queued draft, and enqueue the read. Caller commits."""
    root = check_site_url(url)  # raises SiteSetupError for a bad or private URL
    draft = SiteSetupDraft(tenant_id=tenant_id, source_url=root, status="queued",
                           created_by_user_id=actor_user_id)
    session.add(draft)
    await session.flush()
    await enqueue(
        session,
        tenant_id=tenant_id,
        job_type=JobType.SITE_SETUP,
        idempotency_key=f"site_setup:{draft.id}",
        payload={"draft_id": str(draft.id)},
    )
    await record_audit(
        session,
        action=AuditAction.GOVERNANCE_EVENT,
        tenant_id=tenant_id,
        actor_user_id=actor_user_id,
        event_type="site_setup.draft_created",
        resource_type="site_setup_draft",
        resource_id=draft.id,
        detail={"host": root.split("/")[2]},
        commit=False,
    )
    return draft


async def read_draft(
    session: AsyncSession,
    *,
    tenant_id: uuid.UUID,
    draft_id: uuid.UUID,
    fetcher: Fetcher | None = None,
) -> SiteSetupDraft:
    """Run the site read for one draft (called by the job). Caller commits."""
    fetcher = fetcher or fetch_page  # resolved at call time, so tests can substitute it
    draft = await _draft_for(session, tenant_id, draft_id)
    if draft.status not in ("queued", "failed"):
        return draft  # already read; a replayed job does nothing
    draft.status = "crawling"
    try:
        pages, facts = await read_site(draft.source_url, fetcher=fetcher)
    except SiteSetupError as exc:
        draft.status = "failed"
        draft.error = str(exc)[:300]
        draft.updated_at = _now()
        return draft
    draft.facts = [f.as_dict() for f in facts]
    draft.pages_visited = pages
    draft.status = "draft"
    draft.error = ""
    draft.updated_at = _now()
    return draft


async def approve(
    session: AsyncSession,
    *,
    tenant_id: uuid.UUID,
    draft_id: uuid.UUID,
    fact_indices: list[int],
    actor_user_id: uuid.UUID | None,
) -> SiteSetupDraft:
    draft = await _draft_for(session, tenant_id, draft_id)
    if draft.status != "draft":
        raise SiteSetupRefused(f"draft is {draft.status}, not ready for approval")
    chosen = sorted(set(fact_indices))
    if not chosen:
        raise SiteSetupRefused("select at least one fact")
    if any(i < 0 or i >= len(draft.facts) for i in chosen):
        raise SiteSetupRefused("fact index out of range")
    if not all(publishable(draft.facts[i]) for i in chosen):
        raise SiteSetupRefused("a selected fact has no source")
    draft.approved_facts = chosen
    draft.status = "approved"
    draft.approved_by_user_id = actor_user_id
    draft.approved_at = _now()
    draft.updated_at = _now()
    await record_audit(
        session,
        action=AuditAction.GOVERNANCE_EVENT,
        tenant_id=tenant_id,
        actor_user_id=actor_user_id,
        event_type="site_setup.approved",
        resource_type="site_setup_draft",
        resource_id=draft.id,
        detail={"facts": len(chosen)},
        commit=False,
    )
    return draft


def knowledge_updates(facts: list[dict]) -> dict:
    """Map approved facts onto tenant knowledge-base keys. Only sourced facts are used."""
    updates: dict[str, object] = {}
    services: list[str] = []
    faqs: dict[str, str] = {}
    for fact in facts:
        if not publishable(fact):
            continue
        kind = fact["kind"]
        if kind == "service_price":
            if fact["value"] not in services:
                services.append(fact["value"])
        elif kind == "faq":
            faqs[fact["key"]] = fact["value"]
        elif kind in KB_KEY:
            key = KB_KEY[kind]
            if key in updates and updates[key] != fact["value"]:
                updates[key] = f"{updates[key]}; {fact['value']}"
            else:
                updates.setdefault(key, fact["value"])
    if services:
        updates["services"] = services
    updates.update(faqs)
    return updates


async def publish(
    session: AsyncSession,
    *,
    tenant_id: uuid.UUID,
    draft_id: uuid.UUID,
    actor_user_id: uuid.UUID | None,
) -> tuple[SiteSetupDraft, dict]:
    draft = await _draft_for(session, tenant_id, draft_id)
    if draft.status != "approved":
        raise SiteSetupRefused(f"draft is {draft.status}, not approved")
    approved = [draft.facts[i] for i in draft.approved_facts]
    if not approved or not all(publishable(f) for f in approved):
        raise SiteSetupRefused("approved facts are incomplete; nothing published")
    updates = knowledge_updates(approved)
    tenant = await session.get(Tenant, tenant_id)
    if tenant is None:
        raise SiteSetupRefused("tenant not found")
    tenant.knowledge_base = {**(tenant.knowledge_base or {}), **updates}
    draft.status = "published"
    draft.published_at = _now()
    draft.updated_at = _now()
    await record_audit(
        session,
        action=AuditAction.GOVERNANCE_EVENT,
        tenant_id=tenant_id,
        actor_user_id=actor_user_id,
        event_type="site_setup.published",
        resource_type="site_setup_draft",
        resource_id=draft.id,
        detail={"keys": sorted(updates), "facts": len(approved)},
        commit=False,
    )
    return draft, updates


async def list_drafts(session: AsyncSession, tenant_id: uuid.UUID) -> list[SiteSetupDraft]:
    rows = await session.execute(
        select(SiteSetupDraft)
        .where(SiteSetupDraft.tenant_id == tenant_id)
        .order_by(SiteSetupDraft.created_at.desc())
        .limit(50)
    )
    return list(rows.scalars().all())


async def get_draft(session: AsyncSession, tenant_id: uuid.UUID, draft_id: uuid.UUID) -> SiteSetupDraft:
    return await _draft_for(session, tenant_id, draft_id)


__all__ = [
    "Fact",
    "SiteSetupRefused",
    "approve",
    "create_draft",
    "get_draft",
    "knowledge_updates",
    "list_drafts",
    "publish",
    "read_draft",
]
