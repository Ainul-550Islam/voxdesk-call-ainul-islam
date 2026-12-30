# File: app/services/call_link_service.py — F3: shareable public call links
"""Create, verify, revoke and spend the quota of a public call link.

The security shape, stated once so the routes stay thin:

* **The key is the credential.** ``vdcl_<32 url-safe bytes>``; only its SHA-256
  hash is stored, so a leaked database cannot be turned back into working links.
* **The link, not the visitor, decides the limits.** ``max_call_seconds`` and
  ``daily_call_cap`` live on the row. Nobody can raise them by calling the public
  endpoint, and the cap is spent server-side before a call is created.
* **Revocation is immediate and terminal.** A revoked link fails verification on
  the next request; there is no cache to wait out.
* **The public surface answers with the minimum.** Metadata returns the agent id,
  the label, the limits and the time left — never the tenant's name, settings,
  balance or call history.

The QR code is generated here rather than in the browser so the same PNG can be
printed, emailed or pasted into a chat without depending on a third-party image
service (which would leak the link to that service).
"""

from __future__ import annotations

import hashlib
import io
import secrets
import uuid
from datetime import date, datetime, timedelta, timezone
from typing import Any, Sequence

import segno
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.core.logging import log
from app.db.call_link_models import CallLink, CallLinkStatusEnum

#: Prefix that makes a call-link key recognisable in a log or a URL bar.
PUBLIC_KEY_PREFIX = "vdcl_"

#: Defaults for a link with no explicit limits. Small enough that a forwarded
#: link cannot become an unbounded free phone line.
DEFAULT_MAX_CALL_SECONDS = 300
DEFAULT_DAILY_CALL_CAP = 50
MAX_DAILY_CALL_CAP = 5000
MIN_CALL_SECONDS = 30
MAX_CALL_SECONDS = 3600

#: How long the key prefix kept for display purposes is.
_PREFIX_DISPLAY_LENGTH = 13


class CallLinkError(RuntimeError):
    """A refused call-link operation, with an HTTP shape the routes can return."""

    def __init__(self, status_code: int, code: str, message: str) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.code = code
        self.message = message


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _hash_key(raw_key: str) -> str:
    return hashlib.sha256(raw_key.encode("utf-8")).hexdigest()


def generate_key() -> tuple[str, str, str]:
    """Return ``(raw_key, prefix, sha256)`` for a brand-new link.

    The raw key is returned once, from the create call, and never stored.
    """
    raw = f"{PUBLIC_KEY_PREFIX}{secrets.token_urlsafe(32)}"
    return raw, raw[:_PREFIX_DISPLAY_LENGTH], _hash_key(raw)


def normalize_key(raw_key: str | None) -> str:
    """Trim a key that arrived from a URL path or a header; refuse an empty one."""
    cleaned = str(raw_key or "").strip()
    if not cleaned:
        raise CallLinkError(404, "CALL_LINK_NOT_FOUND", "Call link not found.")
    return cleaned


def public_url(raw_key: str, *, base_url: str | None = None) -> str:
    """The shareable page URL. It carries the key in the path, never a query param."""
    root = (base_url or settings.public_base_url or "").rstrip("/")
    return f"{root}/call/{raw_key}"


def clamp_limits(
    *, max_call_seconds: int | None, daily_call_cap: int | None
) -> tuple[int, int]:
    """Keep the two limits inside the range this service is willing to promise."""
    seconds = DEFAULT_MAX_CALL_SECONDS if max_call_seconds is None else int(max_call_seconds)
    cap = DEFAULT_DAILY_CALL_CAP if daily_call_cap is None else int(daily_call_cap)
    if not (MIN_CALL_SECONDS <= seconds <= MAX_CALL_SECONDS):
        raise CallLinkError(
            422,
            "CALL_LINK_LIMIT_INVALID",
            f"max_call_seconds must be between {MIN_CALL_SECONDS} and {MAX_CALL_SECONDS}.",
        )
    if not (1 <= cap <= MAX_DAILY_CALL_CAP):
        raise CallLinkError(
            422,
            "CALL_LINK_LIMIT_INVALID",
            f"daily_call_cap must be between 1 and {MAX_DAILY_CALL_CAP}.",
        )
    return seconds, cap


# --------------------------------------------------------------------------- #
# create / list / revoke (operator side)
# --------------------------------------------------------------------------- #

async def create_link(
    session: AsyncSession,
    *,
    tenant_id: uuid.UUID,
    agent_id: str,
    label: str = "",
    environment_id: uuid.UUID | None = None,
    max_call_seconds: int | None = None,
    daily_call_cap: int | None = None,
    allowed_origins: Sequence[str] | None = None,
    expires_in_days: int | None = None,
    created_by: uuid.UUID | None = None,
) -> tuple[CallLink, str]:
    """Create a link and return it with its one-and-only plaintext key."""
    if not str(agent_id or "").strip():
        raise CallLinkError(422, "CALL_LINK_AGENT_REQUIRED", "agent_id is required.")
    seconds, cap = clamp_limits(
        max_call_seconds=max_call_seconds, daily_call_cap=daily_call_cap
    )
    raw_key, prefix, key_hash = generate_key()
    expires_at = (
        _now() + timedelta(days=int(expires_in_days)) if expires_in_days else None
    )
    link = CallLink(
        id=uuid.uuid4(),
        tenant_id=tenant_id,
        environment_id=environment_id,
        agent_id=str(agent_id).strip(),
        label=str(label or "").strip()[:200],
        key_prefix=prefix,
        key_hash=key_hash,
        status=CallLinkStatusEnum.ACTIVE.value,
        max_call_seconds=seconds,
        daily_call_cap=cap,
        daily_count=0,
        daily_count_date=None,
        total_calls=0,
        allowed_origins=[str(origin).strip() for origin in (allowed_origins or ()) if str(origin).strip()],
        created_by=created_by,
        expires_at=expires_at,
    )
    session.add(link)
    await session.flush()
    log.info(
        "call_link.created",
        tenant_id=str(tenant_id),
        call_link_id=str(link.id),
        agent_id=link.agent_id,
        max_call_seconds=link.max_call_seconds,
        daily_call_cap=link.daily_call_cap,
        # The key itself is never logged: a log line is a copy of a credential.
        key_prefix=link.key_prefix,
    )
    return link, raw_key


async def list_links(
    session: AsyncSession, *, tenant_id: uuid.UUID, include_revoked: bool = False
) -> list[CallLink]:
    """Every link this tenant owns, newest first."""
    statement = select(CallLink).where(CallLink.tenant_id == tenant_id)
    if not include_revoked:
        statement = statement.where(CallLink.status == CallLinkStatusEnum.ACTIVE.value)
    statement = statement.order_by(CallLink.created_at.desc())
    return list((await session.execute(statement)).scalars())


async def get_link(
    session: AsyncSession, *, tenant_id: uuid.UUID, link_id: uuid.UUID
) -> CallLink:
    """Fetch one link *inside the tenant*, so a cross-tenant id is a 404, not a leak."""
    statement = select(CallLink).where(
        CallLink.id == link_id, CallLink.tenant_id == tenant_id
    )
    link = (await session.execute(statement)).scalar_one_or_none()
    if link is None:
        raise CallLinkError(404, "CALL_LINK_NOT_FOUND", "Call link not found.")
    return link


async def revoke_link(
    session: AsyncSession,
    *,
    tenant_id: uuid.UUID,
    link_id: uuid.UUID,
    revoked_by: uuid.UUID | None = None,
    reason: str = "",
) -> CallLink:
    """Revoke a link. Revoking twice is a no-op that keeps the first timestamp."""
    link = await get_link(session, tenant_id=tenant_id, link_id=link_id)
    if link.status == CallLinkStatusEnum.REVOKED.value:
        return link
    link.status = CallLinkStatusEnum.REVOKED.value
    link.revoked_at = _now()
    link.revoked_by = revoked_by
    link.revoke_reason = (reason or "")[:255] or None
    await session.flush()
    log.info(
        "call_link.revoked",
        tenant_id=str(tenant_id),
        call_link_id=str(link.id),
        key_prefix=link.key_prefix,
    )
    return link


# --------------------------------------------------------------------------- #
# verify / spend (public side)
# --------------------------------------------------------------------------- #

def is_expired(link: CallLink, *, now: datetime | None = None) -> bool:
    if link.expires_at is None:
        return False
    expires_at = link.expires_at
    if expires_at.tzinfo is None:               # a naive column value means UTC
        expires_at = expires_at.replace(tzinfo=timezone.utc)
    return expires_at <= (now or _now())


async def resolve_public_key(session: AsyncSession, raw_key: str | None) -> CallLink:
    """Turn a presented key into a usable link, or refuse with a typed error.

    Every refusal is indistinguishable to the caller except by code: an unknown
    key, a revoked link and an expired one all cost one indexed lookup, and none
    of them says whether the other kind exists.
    """
    cleaned = normalize_key(raw_key)
    statement = select(CallLink).where(CallLink.key_hash == _hash_key(cleaned))
    link = (await session.execute(statement)).scalar_one_or_none()
    if link is None:
        raise CallLinkError(404, "CALL_LINK_NOT_FOUND", "Call link not found.")
    if link.status == CallLinkStatusEnum.REVOKED.value:
        raise CallLinkError(410, "CALL_LINK_REVOKED", "This call link has been revoked.")
    if is_expired(link):
        raise CallLinkError(410, "CALL_LINK_EXPIRED", "This call link has expired.")
    return link


def remaining_today(link: CallLink, *, today: date | None = None) -> int:
    """Calls this link may still start today."""
    day = today or _now().date()
    if link.daily_count_date != day:
        return int(link.daily_call_cap)
    return max(0, int(link.daily_call_cap) - int(link.daily_count))


async def consume_daily_quota(
    session: AsyncSession,
    link: CallLink,
    *,
    today: date | None = None,
    client_ip: str | None = None,
) -> int:
    """Spend one call from today's allowance, or refuse with 429.

    Returns the remaining allowance after the spend. The counter rolls over
    lazily: the first call of a new day resets it, which is why no scheduled job
    is needed to keep the cap honest.
    """
    day = today or _now().date()
    if link.daily_count_date != day:
        link.daily_count_date = day
        link.daily_count = 0
    if int(link.daily_count) >= int(link.daily_call_cap):
        raise CallLinkError(
            429,
            "CALL_LINK_DAILY_CAP_REACHED",
            "This call link has reached its limit for today. Please try again tomorrow.",
        )
    link.daily_count = int(link.daily_count) + 1
    link.total_calls = int(link.total_calls) + 1
    link.last_used_at = _now()
    if client_ip:
        link.last_used_ip = str(client_ip)[:64]
    await session.flush()
    return remaining_today(link, today=day)


# --------------------------------------------------------------------------- #
# projections
# --------------------------------------------------------------------------- #

def public_metadata(link: CallLink, *, today: date | None = None) -> dict[str, Any]:
    """What an anonymous visitor may know about the link — and nothing else.

    Deliberately absent: tenant name, tenant id, plan, balance, call history,
    agent prompt, phone numbers. A public JSON body is a public document.
    """
    return {
        "label": link.label or "Voice call",
        "agent_id": link.agent_id,
        "max_call_seconds": int(link.max_call_seconds),
        "daily_remaining": remaining_today(link, today=today),
        "expires_at": link.expires_at.isoformat() if link.expires_at else None,
        "status": link.status,
    }


def admin_view(link: CallLink, *, raw_url: str | None = None) -> dict[str, Any]:
    """The operator's view of a link. Still no plaintext key — it only exists once."""
    view: dict[str, Any] = {
        "id": str(link.id),
        "agent_id": link.agent_id,
        "label": link.label,
        "key_prefix": link.key_prefix,
        "status": link.status,
        "max_call_seconds": int(link.max_call_seconds),
        "daily_call_cap": int(link.daily_call_cap),
        "daily_count": int(link.daily_count),
        "daily_remaining": remaining_today(link),
        "total_calls": int(link.total_calls),
        "allowed_origins": list(link.allowed_origins or ()),
        "expires_at": link.expires_at.isoformat() if link.expires_at else None,
        "revoked_at": link.revoked_at.isoformat() if link.revoked_at else None,
        "last_used_at": link.last_used_at.isoformat() if link.last_used_at else None,
        "created_at": link.created_at.isoformat() if link.created_at else None,
    }
    if raw_url:
        view["url"] = raw_url
    return view


def qr_png(url: str, *, scale: int = 6, border: int = 2) -> bytes:
    """Render a QR code for `url` as PNG bytes.

    Generated locally with `segno` (pure Python, no network): sending the link to
    a QR image service would hand a working credential to a third party.
    """
    target = str(url or "").strip()
    if not target:
        raise CallLinkError(422, "CALL_LINK_URL_REQUIRED", "A URL is required to build a QR code.")
    buffer = io.BytesIO()
    segno.make(target, error="m").save(
        buffer, kind="png", scale=int(scale), border=int(border)
    )
    return buffer.getvalue()
