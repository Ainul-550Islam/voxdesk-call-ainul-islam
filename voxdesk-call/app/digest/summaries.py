"""P21 per-call summary delivery to the owner's verified destinations.

The summary is built only from the stored call record (time, length, status, and the
post-call summary if one exists). It never invents content. Delivery goes through the same
guarded messaging path as every other outbound SMS or WhatsApp message, and the platform
email sender for email. Each destination is tried once; a failure is recorded in the
result, not retried, so an owner never receives the same summary twice.
"""

from __future__ import annotations

import html
import uuid
from datetime import timezone
from zoneinfo import ZoneInfo

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.digest_models import DigestPreference
from app.db.enterprise_models import MessageChannel
from app.db.models import Call
from app.telephony import phone

DHAKA = ZoneInfo("Asia/Dhaka")
MAX_SUMMARY_CHARS = 480
SMS_CHANNELS = ("sms", "whatsapp")


def build_call_summary(call: Call) -> str:
    """One short line about the call, built from stored fields only."""
    started = call.started_at
    if started.tzinfo is None:
        started = started.replace(tzinfo=timezone.utc)
    when = started.astimezone(DHAKA).strftime("%d %b %Y, %I:%M %p")
    seconds = int(round(call.duration_seconds or 0))
    length = f"{seconds // 60}m {seconds % 60}s"
    status = getattr(call.status, "value", str(call.status))
    parts = [f"Call from {phone.redact(call.from_number)} on {when} (Dhaka), {length}, status {status}."]
    if call.intent:
        parts.append(f"Intent: {call.intent}.")
    if call.booked:
        parts.append("Booked.")
    if call.escalated:
        parts.append("Passed to a person.")
    if call.summary:
        parts.append(call.summary.strip())
    return " ".join(parts)[:MAX_SUMMARY_CHARS]


async def _send_sms_like(session: AsyncSession, *, tenant_id: uuid.UUID, channel: str, to: str, body: str) -> bool:
    from app.messaging.sms import send_outbound_guarded

    row = (
        await session.execute(
            select(MessageChannel).where(
                MessageChannel.tenant_id == tenant_id,
                MessageChannel.channel_type == channel,
                MessageChannel.is_active.is_(True),
            )
        )
    ).scalars().first()
    if row is None:
        return False  # no configured channel for this tenant: nothing is sent, and it is reported
    try:
        result = await send_outbound_guarded(
            session,
            tenant_id=tenant_id,
            channel=row,
            to_number=to,
            message=body,
            metadata={"purpose": "owner_digest"},
            marketing=False,
        )
    except ValueError:
        return False  # a consent, opt-out or policy gate refused the send
    return bool(result)


async def _send_email(*, to: str, subject: str, body: str) -> bool:
    from app.auth.identity import email as identity_email

    rendered = identity_email.RenderedEmail(
        to=to,
        subject=subject,
        text_body=body,
        html_body=f"<p>{html.escape(body)}</p>",
    )
    result = await identity_email.send(rendered)
    return bool(result.delivered)


async def deliver(session: AsyncSession, *, tenant_id: uuid.UUID, pref: DigestPreference, subject: str, body: str) -> bool:
    """Send one destination's digest. A refused or failed send returns False and never aborts the others."""
    from app.auth.identity.exceptions import EmailDeliveryError
    from app.messaging.sms import SmsNotConfiguredError

    try:
        if pref.channel in SMS_CHANNELS:
            return await _send_sms_like(session, tenant_id=tenant_id, channel=pref.channel, to=pref.destination, body=body)
        if pref.channel == "email":
            return await _send_email(to=pref.destination, subject=subject, body=body)
    except (ValueError, SmsNotConfiguredError, EmailDeliveryError):
        return False  # gate refusal, missing provider config, or provider failure: counted as failed
    return False


async def send_call_digest(session: AsyncSession, *, tenant_id: uuid.UUID, call_id: uuid.UUID) -> dict:
    """Send the call's summary to every verified, enabled destination of this tenant."""
    call = (
        await session.execute(select(Call).where(Call.id == call_id, Call.tenant_id == tenant_id))
    ).scalar_one_or_none()
    if call is None:
        return {"sent": 0, "failed": 0, "skipped": 0, "reason": "call not found"}
    prefs = (
        await session.execute(
            select(DigestPreference).where(
                DigestPreference.tenant_id == tenant_id,
                DigestPreference.verified.is_(True),
                DigestPreference.enabled.is_(True),
            )
        )
    ).scalars().all()
    body = build_call_summary(call)
    subject = "VoxDesk call summary"
    sent = failed = 0
    for pref in prefs:
        if await deliver(session, tenant_id=tenant_id, pref=pref, subject=subject, body=body):
            sent += 1
        else:
            failed += 1
    return {"sent": sent, "failed": failed, "skipped": 0 if prefs else 1, "reason": "" if prefs else "no verified destination"}
