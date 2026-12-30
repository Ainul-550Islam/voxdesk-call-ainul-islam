"""P20 spam shield.

Screening runs in the inbound ``/voice`` webhook, after the tenant is known and before a
``Call`` row, a media stream or an agent exists. A blocked call is answered with
``<Reject/>``, which ends it without connecting the agent or any voice.

Rules, in order:
1. Allow list wins. An allowed number is never blocked by the rules below.
2. Block list: a number the owner (or an earlier auto-block) put on the list.
3. Burst: the same number called ``BURST_LIMIT`` or more times in ``BURST_WINDOW``.
4. Attestation: Twilio's ``StirVerstat`` reports ``TN-Validation-Failed`` (the caller ID
   may be spoofed). This is only flagged, not blocked, because some legitimate carriers
   fail validation.

Every block and every flag is recorded as a ``SpamEvent``, and every block also goes to the
audit ledger. Owners can reverse a block; reversing adds the number to the allow list.
Silence and recorded-message detection need the audio stream and are not part of this shield.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth.service import record_audit
from app.db.models import AuditAction, Call
from app.db.spam_models import BlockedCaller, SpamEvent
from app.telephony import phone

BURST_WINDOW = timedelta(minutes=10)
BURST_LIMIT = 5
ATTESTATION_FAILED = "TN-Validation-Failed"

ALLOW = "allow"
BLOCK = "block"


class SpamRefused(ValueError):
    """A list or review action was refused: bad number, unknown entry, or already reversed."""


@dataclass(frozen=True)
class Verdict:
    blocked: bool
    decision: str  # allowed | blocked | flagged
    rule: str
    detail: str


_ALLOWED = Verdict(blocked=False, decision="allowed", rule="", detail="")


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _key(number: str) -> str:
    try:
        return phone.normalize(number)
    except phone.InvalidPhoneNumber as exc:
        raise SpamRefused("number must be a valid phone number") from exc


async def _active(session: AsyncSession, tenant_id: uuid.UUID, number: str, list_kind: str) -> BlockedCaller | None:
    return (
        await session.execute(
            select(BlockedCaller).where(
                BlockedCaller.tenant_id == tenant_id,
                BlockedCaller.phone_e164 == number,
                BlockedCaller.list_kind == list_kind,
                BlockedCaller.removed_at.is_(None),
            )
        )
    ).scalar_one_or_none()


async def screen_inbound(
    session: AsyncSession,
    *,
    tenant_id: uuid.UUID,
    call_sid: str,
    from_number: str,
    to_number: str,
    stir_verstat: str = "",
    now: datetime | None = None,
) -> Verdict:
    """Decide whether to answer an inbound call. Caller commits.

    A redelivered webhook for the same ``call_sid`` returns the verdict already recorded,
    so Twilio retries never create a second event.
    """
    earlier = (
        await session.execute(
            select(SpamEvent).where(SpamEvent.tenant_id == tenant_id, SpamEvent.call_sid == call_sid)
        )
    ).scalars().first()
    if earlier is not None:
        return Verdict(earlier.decision == "blocked", earlier.decision, earlier.rule, earlier.detail)

    try:
        number = _key(from_number)
    except SpamRefused:
        number = from_number.strip()  # unknown or withheld caller ID: the lists cannot match it

    if number and await _active(session, tenant_id, number, ALLOW) is not None:
        return _ALLOWED

    verdict: Verdict | None = None
    if number and await _active(session, tenant_id, number, BLOCK) is not None:
        verdict = Verdict(True, "blocked", "blocklist", "number is on the block list")
    if verdict is None and number:
        moment = now or _now()
        prior = await session.scalar(
            select(func.count(Call.id)).where(
                Call.tenant_id == tenant_id,
                Call.from_number == from_number,
                Call.started_at >= moment - BURST_WINDOW,
            )
        )
        if (prior or 0) >= BURST_LIMIT:
            verdict = Verdict(True, "blocked", "call_burst", f"{prior} calls in the last 10 minutes")
    if verdict is None and stir_verstat == ATTESTATION_FAILED:
        verdict = Verdict(False, "flagged", "attestation_failed", "caller ID failed STIR/SHAKEN validation")
    if verdict is None:
        return _ALLOWED

    session.add(
        SpamEvent(
            tenant_id=tenant_id,
            call_sid=call_sid,
            from_number=from_number,
            to_number=to_number,
            decision=verdict.decision,
            rule=verdict.rule,
            detail=verdict.detail,
        )
    )
    if verdict.blocked:
        await record_audit(
            session,
            action=AuditAction.GOVERNANCE_EVENT,
            tenant_id=tenant_id,
            actor_user_id=None,
            event_type="spam.blocked",
            resource_type="call",
            resource_id=call_sid,
            detail={"rule": verdict.rule},
            commit=False,
        )
    await session.flush()
    return verdict


async def add_entry(
    session: AsyncSession,
    *,
    tenant_id: uuid.UUID,
    number: str,
    list_kind: str,
    reason: str,
    actor_user_id: uuid.UUID | None,
) -> BlockedCaller:
    """Put a number on the allow or block list. The opposite entry for it is removed. Caller commits."""
    if list_kind not in (ALLOW, BLOCK):
        raise SpamRefused("list must be allow or block")
    key = _key(number)
    existing = await _active(session, tenant_id, key, list_kind)
    if existing is not None:
        return existing
    opposite = await _active(session, tenant_id, key, BLOCK if list_kind == ALLOW else ALLOW)
    if opposite is not None:
        opposite.removed_at = _now()
        opposite.removed_by_user_id = actor_user_id
    entry = BlockedCaller(
        tenant_id=tenant_id,
        phone_e164=key,
        list_kind=list_kind,
        reason=reason.strip()[:120],
        source="manual",
        created_by_user_id=actor_user_id,
    )
    session.add(entry)
    await session.flush()
    await record_audit(
        session,
        action=AuditAction.GOVERNANCE_EVENT,
        tenant_id=tenant_id,
        actor_user_id=actor_user_id,
        event_type=f"spam.{list_kind}_added",
        resource_type="blocked_caller",
        resource_id=entry.id,
        detail={"list": list_kind},
        commit=False,
    )
    return entry


async def remove_entry(
    session: AsyncSession, *, tenant_id: uuid.UUID, entry_id: uuid.UUID, actor_user_id: uuid.UUID | None
) -> BlockedCaller:
    """Take a number off its list. The row is kept with ``removed_at`` so the history stays. Caller commits."""
    entry = (
        await session.execute(
            select(BlockedCaller).where(BlockedCaller.id == entry_id, BlockedCaller.tenant_id == tenant_id)
        )
    ).scalar_one_or_none()
    if entry is None or entry.removed_at is not None:
        raise SpamRefused("entry not found or already removed")
    entry.removed_at = _now()
    entry.removed_by_user_id = actor_user_id
    await record_audit(
        session,
        action=AuditAction.GOVERNANCE_EVENT,
        tenant_id=tenant_id,
        actor_user_id=actor_user_id,
        event_type=f"spam.{entry.list_kind}_removed",
        resource_type="blocked_caller",
        resource_id=entry.id,
        detail={"list": entry.list_kind},
        commit=False,
    )
    return entry


async def reverse_event(
    session: AsyncSession, *, tenant_id: uuid.UUID, event_id: uuid.UUID, actor_user_id: uuid.UUID | None
) -> SpamEvent:
    """Undo a block: mark the event reversed and allow the number. Caller commits."""
    event = (
        await session.execute(
            select(SpamEvent).where(SpamEvent.id == event_id, SpamEvent.tenant_id == tenant_id)
        )
    ).scalar_one_or_none()
    if event is None:
        raise SpamRefused("event not found")
    if event.reversed:
        raise SpamRefused("event already reversed")
    if event.decision != "blocked":
        raise SpamRefused("only a block can be reversed")
    event.reversed = True
    event.reversed_by_user_id = actor_user_id
    await add_entry(
        session,
        tenant_id=tenant_id,
        number=event.from_number,
        list_kind=ALLOW,
        reason=f"reversed block: {event.rule}",
        actor_user_id=actor_user_id,
    )
    await record_audit(
        session,
        action=AuditAction.GOVERNANCE_EVENT,
        tenant_id=tenant_id,
        actor_user_id=actor_user_id,
        event_type="spam.block_reversed",
        resource_type="spam_event",
        resource_id=event.id,
        detail={"rule": event.rule},
        commit=False,
    )
    return event


async def list_entries(session: AsyncSession, tenant_id: uuid.UUID) -> list[BlockedCaller]:
    rows = await session.execute(
        select(BlockedCaller)
        .where(BlockedCaller.tenant_id == tenant_id)
        .order_by(BlockedCaller.created_at.desc(), BlockedCaller.id)
        .limit(500)
    )
    return list(rows.scalars().all())


async def list_events(session: AsyncSession, tenant_id: uuid.UUID, limit: int = 200) -> list[SpamEvent]:
    rows = await session.execute(
        select(SpamEvent)
        .where(SpamEvent.tenant_id == tenant_id)
        .order_by(SpamEvent.created_at.desc(), SpamEvent.id)
        .limit(min(max(limit, 1), 500))
    )
    return list(rows.scalars().all())
