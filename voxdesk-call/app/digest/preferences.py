"""P21 owner digest preferences: add a destination, prove the owner controls it, enable or delete it.

A destination is verified by sending a 6-digit code to it and having the owner enter the
code while signed in. Only the SHA-256 of the code is stored, the code expires after
``CODE_TTL``, and it locks after ``MAX_ATTEMPTS`` wrong entries.
"""

from __future__ import annotations

import hashlib
import re
import secrets
import uuid
from collections.abc import Awaitable, Callable
from datetime import datetime, timedelta, timezone

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth.service import record_audit
from app.db.digest_models import DigestPreference
from app.db.models import AuditAction
from app.telephony import phone

CHANNELS = ("sms", "whatsapp", "email")
CODE_TTL = timedelta(minutes=10)
MAX_ATTEMPTS = 5
_EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")

Sender = Callable[[AsyncSession, DigestPreference, str], Awaitable[bool]]


class PreferenceRefused(ValueError):
    """A preference action was refused: bad destination, wrong or expired code, or not found."""


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _hash(code: str) -> str:
    return hashlib.sha256(code.encode("utf-8")).hexdigest()


def _new_code() -> str:
    return f"{secrets.randbelow(1_000_000):06d}"


def _normalize(channel: str, destination: str) -> str:
    if channel not in CHANNELS:
        raise PreferenceRefused("channel must be sms, whatsapp or email")
    if channel == "email":
        value = destination.strip().lower()
        if len(value) > 320 or not _EMAIL_RE.match(value):
            raise PreferenceRefused("enter a valid email address")
        return value
    try:
        return phone.normalize(destination)
    except phone.InvalidPhoneNumber as exc:
        raise PreferenceRefused("enter a valid phone number, with country code") from exc


async def send_code(session: AsyncSession, pref: DigestPreference, code: str) -> bool:
    """Deliver the verification code through the same channel the digest will use."""
    from app.digest import summaries

    body = f"VoxDesk: your call-summary code is {code}. It expires in 10 minutes."
    return await summaries.deliver(
        session, tenant_id=pref.tenant_id, pref=pref,
        subject="VoxDesk call-summary code", body=body,
    )


async def add_preference(
    session: AsyncSession,
    *,
    tenant_id: uuid.UUID,
    user_id: uuid.UUID,
    channel: str,
    destination: str,
    sender: Sender | None = None,
) -> tuple[DigestPreference, bool]:
    """Create or refresh an unverified destination and send it a code. Returns (preference, code_sent).

    Caller commits. If the code cannot be delivered the preference stays unverified and
    ``code_sent`` is False, so the owner can try again.
    """
    value = _normalize(channel, destination)
    pref = (
        await session.execute(
            select(DigestPreference).where(
                DigestPreference.tenant_id == tenant_id,
                DigestPreference.user_id == user_id,
                DigestPreference.channel == channel,
                DigestPreference.destination == value,
            )
        )
    ).scalar_one_or_none()
    if pref is not None and pref.verified:
        return pref, True
    if pref is None:
        pref = DigestPreference(tenant_id=tenant_id, user_id=user_id, channel=channel, destination=value)
        session.add(pref)
    code = _new_code()
    pref.verify_code_hash = _hash(code)
    pref.verify_expires_at = _now() + CODE_TTL
    pref.verify_attempts = 0
    pref.verified = False
    pref.updated_at = _now()
    await session.flush()

    send = sender or send_code
    try:
        sent = bool(await send(session, pref, code))
    except Exception:  # noqa: BLE001 - reported as "code not sent", never raised to the owner
        sent = False
    await record_audit(
        session,
        action=AuditAction.GOVERNANCE_EVENT,
        tenant_id=tenant_id,
        actor_user_id=user_id,
        event_type="digest.code_sent" if sent else "digest.code_not_sent",
        resource_type="digest_preference",
        resource_id=pref.id,
        detail={"channel": channel},
        commit=False,
    )
    return pref, sent


async def verify_preference(
    session: AsyncSession,
    *,
    tenant_id: uuid.UUID,
    user_id: uuid.UUID,
    pref_id: uuid.UUID,
    code: str,
    now: datetime | None = None,
) -> DigestPreference:
    """Check the code. A wrong code is counted; the caller commits so the count is kept."""
    pref = await _owned(session, tenant_id, user_id, pref_id)
    if pref.verified:
        return pref
    moment = now or _now()
    if not pref.verify_code_hash or pref.verify_expires_at is None:
        raise PreferenceRefused("no code is pending; add the destination again")
    expires = pref.verify_expires_at
    if expires.tzinfo is None:
        expires = expires.replace(tzinfo=timezone.utc)
    if moment > expires:
        raise PreferenceRefused("the code has expired; add the destination again")
    if pref.verify_attempts >= MAX_ATTEMPTS:
        raise PreferenceRefused("too many wrong codes; add the destination again")
    if not secrets.compare_digest(pref.verify_code_hash, _hash(code.strip())):
        pref.verify_attempts += 1
        pref.updated_at = moment
        await session.flush()
        raise PreferenceRefused("the code is wrong")
    pref.verified = True
    pref.verified_at = moment
    pref.enabled = True
    pref.verify_code_hash = ""
    pref.verify_expires_at = None
    pref.verify_attempts = 0
    pref.updated_at = moment
    await record_audit(
        session,
        action=AuditAction.GOVERNANCE_EVENT,
        tenant_id=tenant_id,
        actor_user_id=user_id,
        event_type="digest.verified",
        resource_type="digest_preference",
        resource_id=pref.id,
        detail={"channel": pref.channel},
        commit=False,
    )
    await session.flush()
    return pref


async def set_enabled(
    session: AsyncSession, *, tenant_id: uuid.UUID, user_id: uuid.UUID, pref_id: uuid.UUID, enabled: bool
) -> DigestPreference:
    pref = await _owned(session, tenant_id, user_id, pref_id)
    if enabled and not pref.verified:
        raise PreferenceRefused("verify the destination before enabling it")
    pref.enabled = enabled
    pref.updated_at = _now()
    await session.flush()
    return pref


async def delete_preference(session: AsyncSession, *, tenant_id: uuid.UUID, user_id: uuid.UUID, pref_id: uuid.UUID) -> None:
    pref = await _owned(session, tenant_id, user_id, pref_id)
    await session.delete(pref)
    await session.flush()


async def list_preferences(session: AsyncSession, *, tenant_id: uuid.UUID, user_id: uuid.UUID) -> list[DigestPreference]:
    rows = await session.execute(
        select(DigestPreference)
        .where(DigestPreference.tenant_id == tenant_id, DigestPreference.user_id == user_id)
        .order_by(DigestPreference.created_at, DigestPreference.id)
    )
    return list(rows.scalars().all())


async def _owned(session: AsyncSession, tenant_id: uuid.UUID, user_id: uuid.UUID, pref_id: uuid.UUID) -> DigestPreference:
    pref = (
        await session.execute(
            select(DigestPreference).where(
                DigestPreference.id == pref_id,
                DigestPreference.tenant_id == tenant_id,
                DigestPreference.user_id == user_id,
            )
        )
    ).scalar_one_or_none()
    if pref is None:
        raise PreferenceRefused("destination not found")
    return pref
