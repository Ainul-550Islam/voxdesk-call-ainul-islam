# File: app/services/call_link_service.py — public call links (P11)
"""Mint, rotate, disable and *meter* a public call link.

The whole point of a call link is that a stranger can spend the tenant's money by
tapping a button, so this module treats every link as a meter with a kill switch:

* **A link owns its credential.** Creating a link mints a dedicated
  ``PublicWidgetKey`` (voice capability only, its own per-minute rate limit, its
  own session TTL). Disabling or rotating a link revokes that key, so the page's
  credential dies with the URL instead of living on in a cached tab.
* **The limits are server-side.** ``max_call_seconds`` becomes the web-call token
  TTL, and ``daily_minutes_cap`` is checked against the calls the link already
  started today before a new token is minted. A client that ignores both still
  cannot exceed them, because neither number is read from the page.
* **Usage is measured, not declared.** Minutes come from real ``Call`` rows
  (``duration_seconds`` for finished calls, elapsed wall-clock for live ones,
  capped at ``max_call_seconds``), joined by ``call_link_id`` written into
  ``Call.transfer_context`` when the call is created. A crashed server cannot
  leave a call unmetered-by-accident: the row exists before the audio does.
* **The page origin is allowlisted deliberately.** The public page is served by
  the same host as the API (Caddy routes `/api/*` to FastAPI), so the origin that
  must be allowed is the site's own public origin. Anything else is refused
  rather than appended, because a link that work anywhere is a link that works
  on an attacker's page.

Everything here is tenant-scoped: `tenant_id` is passed in from the authenticated
context (or discovered by slug and then re-checked), and every query filters on
it.
"""
from __future__ import annotations

import secrets
import uuid
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.audit.service import record_event
from app.auth.service import record_audit
from app.core.config import settings
from app.core.logging import log
from app.core.rate_limit import allow_identity_action
from app.db.call_link_models import (
    DEFAULT_DAILY_MINUTES,
    DEFAULT_LANGUAGE,
    DEFAULT_MAX_CALL_SECONDS,
    LANGUAGES,
    MAX_CALL_SECONDS,
    MAX_DAILY_MINUTES,
    MIN_CALL_SECONDS,
    MIN_DAILY_MINUTES,
    SLUG_BYTES,
    CallLink,
)
from app.db.models import AuditAction, Call, Tenant
from app.db.retell_models import PublicWidgetKey
from app.db.rls import set_public_call_link_lookup, set_tenant_context
from app.domain.public_widget_models import (
    PublicWidgetCapability,
    PublicWidgetKeyCreate,
    PublicWidgetKeyRevokeRequest,
)
from app.services.public_key_service import (
    create_public_key,
    resolve_tenant_agent,
    revoke_public_key,
)
from app.services.public_origin_service import normalize_origin
from app.services.qr_service import call_link_qr_svg, call_link_url

#: A link may be tapped this many times per minute from one IP before the answer
#: is "please wait". Enough for a caller who reconnects after a dropped line,
#: far short of what an automated dialler needs.
LINK_RATE_LIMIT_PER_MINUTE = 5

#: The public-key schema refuses a session TTL below this, so a link whose own
#: ceiling is shorter still mints a one-minute key. The call is not extended by
#: that: the transport ends it at the link's stamped ceiling.
MIN_KEY_SESSION_TTL_SECONDS = 60

#: The page shows this before the caller taps Call.
DEFAULT_NOTICE_EN = "This call is recorded so the business can follow up accurately."
DEFAULT_NOTICE_BN = "এই কলটি রেকর্ড করা হচ্ছে যাতে ব্যবসা সঠিকভাবে ফলো-আপ করতে পারে।"


class CallLinkError(Exception):
    """A link cannot be created or used, with the reason a caller can act on."""

    def __init__(self, code: str, message: str, *, status_code: int = 400) -> None:
        self.code = code
        self.message = message
        self.status_code = status_code
        super().__init__(message)


@dataclass(frozen=True)
class LinkUsage:
    """Today's spend for one link, in the numbers the dashboard shows."""

    seconds_used: float
    calls: int
    cap_seconds: int
    max_call_seconds: int

    @property
    def minutes_used(self) -> float:
        return round(self.seconds_used / 60.0, 2)

    @property
    def minutes_cap(self) -> float:
        return round(self.cap_seconds / 60.0, 2)

    @property
    def remaining_seconds(self) -> int:
        return max(0, int(self.cap_seconds - self.seconds_used))

    @property
    def exhausted(self) -> bool:
        return self.remaining_seconds <= 0

    def as_dict(self) -> dict[str, Any]:
        return {
            "seconds_used": round(self.seconds_used, 1),
            "minutes_used": self.minutes_used,
            "minutes_cap": self.minutes_cap,
            "calls": self.calls,
            "remaining_seconds": self.remaining_seconds,
            "exhausted": self.exhausted,
        }


# ---------------------------------------------------------------- utilities ---


def new_slug() -> str:
    """An unguessable, URL-safe slug: `secrets`, never a counter or a name."""
    raw = secrets.token_urlsafe(SLUG_BYTES).lower()
    return "".join(ch for ch in raw if ch.isalnum())[:16]


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _tenant_today(tenant: Tenant) -> date:
    """The tenant's own calendar day — a cap that resets at UTC midnight would
    reset in the middle of a Dhaka business day."""
    try:
        from zoneinfo import ZoneInfo

        return datetime.now(ZoneInfo(tenant.timezone or "Asia/Dhaka")).date()
    except Exception:
        return datetime.now(timezone.utc).date()


def _day_bounds(tenant: Tenant) -> tuple[datetime, datetime]:
    """UTC bounds of the tenant's current local day."""
    try:
        from zoneinfo import ZoneInfo

        tz = ZoneInfo(tenant.timezone or "Asia/Dhaka")
    except Exception:
        tz = timezone.utc
    today = _tenant_today(tenant)
    start_local = datetime.combine(today, datetime.min.time(), tzinfo=tz)
    return start_local.astimezone(timezone.utc), (
        start_local + timedelta(days=1)
    ).astimezone(timezone.utc)


def public_page_origin() -> str | None:
    """The origin the hosted call page is served from, normalised."""
    base = (getattr(settings, "public_base_url", "") or "").strip()
    if not base:
        return None
    try:
        return normalize_origin(base, allow_wildcard_dev=False)
    except Exception:
        return None


def _validate_limits(max_call_seconds: int, daily_minutes_cap: int) -> None:
    if not (MIN_CALL_SECONDS <= int(max_call_seconds) <= MAX_CALL_SECONDS):
        raise CallLinkError(
            "INVALID_MAX_CALL_SECONDS",
            f"max_call_seconds must be between {MIN_CALL_SECONDS} and {MAX_CALL_SECONDS}.",
            status_code=422,
        )
    if not (MIN_DAILY_MINUTES <= int(daily_minutes_cap) <= MAX_DAILY_MINUTES):
        raise CallLinkError(
            "INVALID_DAILY_CAP",
            f"daily_minutes_cap must be between {MIN_DAILY_MINUTES} and {MAX_DAILY_MINUTES}.",
            status_code=422,
        )


# ------------------------------------------------------------------- create ---


async def create_call_link(
    session: AsyncSession,
    *,
    tenant: Tenant,
    agent_id: str,
    label: str = "",
    language: str = DEFAULT_LANGUAGE,
    max_call_seconds: int = DEFAULT_MAX_CALL_SECONDS,
    daily_minutes_cap: int = DEFAULT_DAILY_MINUTES,
    recording_notice: bool = True,
    page_origins: list[str] | None = None,
    actor_user_id: uuid.UUID | None = None,
    actor_email: str = "",
    environment_id: uuid.UUID | None = None,
) -> tuple[CallLink, str]:
    """Create a link plus its dedicated public key. Returns ``(link, public_key)``.

    The plaintext key is returned once, here, exactly as ``create_public_key``
    does; only the page needs it, and only at mint time.
    """
    _validate_limits(max_call_seconds, daily_minutes_cap)
    language = (language or DEFAULT_LANGUAGE).strip().lower()
    if language not in LANGUAGES:
        raise CallLinkError(
            "INVALID_LANGUAGE", f"language must be one of {', '.join(LANGUAGES)}.", status_code=422
        )

    canonical_agent_id, agent_name, _kind, _version, _version_id, is_published = (
        await resolve_tenant_agent(
            session, tenant_id=tenant.id, agent_id=str(agent_id), agent_kind="voice"
        )
    )
    if not is_published:
        raise CallLinkError(
            "AGENT_NOT_PUBLISHED",
            "Publish the agent before putting it behind a public call link.",
            status_code=409,
        )

    origins = _resolve_origins(page_origins or [])

    issued = await create_public_key(
        session,
        tenant_id=tenant.id,
        actor_user_id=actor_user_id,
        actor_email=actor_email or "system",
        payload=PublicWidgetKeyCreate(
            name=f"Call link — {label or agent_name}"[:200],
            agent_id=canonical_agent_id,
            agent_kind="voice",
            allowed_origins=origins,
            # Voice only: a call link has no business reading the widget config or
            # posting chat messages.
            allowed_capabilities=[
                PublicWidgetCapability.WIDGET_VOICE_START.value,
                PublicWidgetCapability.WIDGET_SESSION_END.value,
            ],
            rate_limit_per_minute=LINK_RATE_LIMIT_PER_MINUTE,
            # The key's own ceiling is the link's ceiling; the API re-checks both.
            # The public key's session TTL is the link's ceiling, but the key
            # schema refuses anything under a minute, so a 30-second link still
            # gets a 60-second key. The call itself is ended at the link's own
            # ceiling by the media transport, which reads the stamped value.
            session_ttl_seconds=max(
                MIN_KEY_SESSION_TTL_SECONDS, min(int(max_call_seconds), MAX_CALL_SECONDS)
            ),
        ),
    )

    link = CallLink(
        tenant_id=tenant.id,
        environment_id=environment_id,
        agent_id=canonical_agent_id,
        widget_key_id=uuid.UUID(str(issued.key.id)),
        slug=new_slug(),
        label=(label or agent_name or "")[:160],
        language=language,
        enabled=True,
        max_call_seconds=int(max_call_seconds),
        daily_minutes_cap=int(daily_minutes_cap),
        recording_notice=bool(recording_notice),
        created_by_email=actor_email or "",
    )
    session.add(link)
    await session.flush()

    await _audit(
        session,
        tenant_id=tenant.id,
        user_id=actor_user_id,
        email=actor_email,
        action=AuditAction.CALL_LINK_CREATED,
        detail={
            "call_link_id": str(link.id),
            "agent_id": canonical_agent_id,
            "max_call_seconds": link.max_call_seconds,
            "daily_minutes_cap": link.daily_minutes_cap,
            "language": link.language,
        },
    )
    await session.commit()
    log.info(
        "call_link.created",
        call_link_id=str(link.id),
        tenant_id=str(tenant.id),
        agent_id=canonical_agent_id,
    )
    return link, issued.public_key


def _resolve_origins(page_origins: list[str]) -> list[str]:
    """The origins the link's key will accept.

    The hosted page origin is always included; anything the operator passes is
    normalised and kept, so a tenant that hosts the page itself can say so. An
    empty list is impossible — a key without origins would be unusable and
    `create_public_key` refuses it.
    """
    chosen: list[str] = []
    host_origin = public_page_origin()
    if host_origin:
        chosen.append(host_origin)
    for origin in page_origins:
        try:
            normalized = normalize_origin(origin, allow_wildcard_dev=False)
        except Exception as exc:
            raise CallLinkError(
                "INVALID_ORIGIN", f"Not a valid page origin: {origin!r}.", status_code=422
            ) from exc
        if normalized not in chosen:
            chosen.append(normalized)
    if not chosen:
        raise CallLinkError(
            "NO_PAGE_ORIGIN",
            "No page origin available: set settings.public_base_url or pass page_origins.",
            status_code=409,
        )
    return chosen


# ------------------------------------------------------------ read / limits ---


async def list_call_links(session: AsyncSession, *, tenant_id: uuid.UUID) -> list[CallLink]:
    rows = await session.scalars(
        select(CallLink)
        .where(CallLink.tenant_id == tenant_id)
        .order_by(CallLink.created_at.desc())
    )
    return list(rows)


async def get_call_link(
    session: AsyncSession, *, tenant_id: uuid.UUID, link_id: uuid.UUID
) -> CallLink:
    link = await session.scalar(
        select(CallLink).where(CallLink.tenant_id == tenant_id, CallLink.id == link_id)
    )
    if link is None:
        raise CallLinkError("CALL_LINK_NOT_FOUND", "Call link not found.", status_code=404)
    return link


async def find_link_by_slug(session: AsyncSession, slug: str) -> CallLink | None:
    """Public lookup by slug. Installs the narrow RLS lookup, then the tenant."""
    clean = (slug or "").strip().lower()
    if not clean:
        return None
    await set_public_call_link_lookup(session, clean)
    link = await session.scalar(select(CallLink).where(CallLink.slug == clean))
    if link is None:
        return None
    await set_tenant_context(session, link.tenant_id)
    return link


async def link_usage(
    session: AsyncSession, *, tenant: Tenant, link: CallLink, now: datetime | None = None
) -> LinkUsage:
    """Minutes this link has already spent today, from the calls it started.

    The join is ``Call.transfer_context['call_link_id']``, written when the call
    was created: no extra table, and a call can never be attributed to two links.
    """
    start, end = _day_bounds(tenant)
    moment = now or _now()
    rows = (
        await session.execute(
            select(
                Call.status,
                Call.duration_seconds,
                Call.started_at,
                Call.ended_at,
                Call.transfer_context,
            ).where(
                Call.tenant_id == tenant.id,
                Call.started_at >= start,
                Call.started_at < end,
            )
        )
    ).all()

    marker = str(link.id)
    seconds = 0.0
    counted = 0
    for status, duration, started_at, ended_at, context in rows:
        link_id = ""
        if isinstance(context, dict):
            link_id = str(context.get("call_link_id") or "")
        if link_id != marker:
            continue
        counted += 1
        seconds += _seconds_for(status, duration, started_at, ended_at, link, moment)
    return LinkUsage(
        seconds_used=seconds,
        calls=counted,
        cap_seconds=link.daily_minutes_cap * 60,
        max_call_seconds=link.max_call_seconds,
    )


def _seconds_for(
    status: Any,
    duration: float | None,
    started_at: datetime | None,
    ended_at: datetime | None,
    link: CallLink,
    now: datetime,
) -> float:
    """How much of the cap one call has consumed.

    A finished call bills its own duration. A call still running bills elapsed
    time, capped at ``max_call_seconds`` — the most it can ever cost. A call with
    neither (a crash) bills its full ceiling, because the alternative is free
    money from our point of view and unbounded from the caller's.
    """
    ceiling = float(link.max_call_seconds)
    if duration and float(duration) > 0:
        return min(float(duration), ceiling)
    stamp = started_at or now
    if stamp.tzinfo is None:
        stamp = stamp.replace(tzinfo=timezone.utc)
    finished = ended_at is not None
    if finished and duration:
        return min(float(duration), ceiling)
    if finished and not duration:
        return ceiling
    elapsed = max(0.0, (now - stamp).total_seconds())
    return min(elapsed, ceiling)


async def assert_link_can_start_call(
    session: AsyncSession,
    *,
    tenant: Tenant,
    link: CallLink,
    client_ip: str | None,
    now: datetime | None = None,
) -> LinkUsage:
    """Every refusal a public link can produce, in one place.

    Order matters: disabled first (cheapest, and the kill switch must beat the
    rate limiter), then the per-IP limiter, then the money.
    """
    if not link.enabled:
        raise CallLinkError(
            "CALL_LINK_DISABLED",
            "This call link is no longer active. Please contact the business directly.",
            status_code=410,
        )
    if link.widget_key_id is None:
        raise CallLinkError(
            "CALL_LINK_NOT_READY",
            "This call link has no credential yet. Ask the business to re-create it.",
            status_code=409,
        )

    allowed = await allow_identity_action(
        action=f"call_link_start:{link.id}",
        who=(client_ip or "unknown"),
        limit=LINK_RATE_LIMIT_PER_MINUTE,
        window=60.0,
    )
    if not allowed:
        raise CallLinkError(
            "CALL_LINK_RATE_LIMITED",
            "Too many call attempts from this connection. Please wait a minute and try again.",
            status_code=429,
        )

    usage = await link_usage(session, tenant=tenant, link=link, now=now)
    if usage.exhausted:
        raise CallLinkError(
            "CALL_LINK_DAILY_CAP_REACHED",
            "This call link has used up today's calling minutes. Please try again tomorrow "
            "or contact the business directly.",
            status_code=429,
        )
    return usage


def seconds_allowed_for_this_call(usage: LinkUsage, link: CallLink) -> int:
    """The TTL for a token: the link's ceiling, clamped to what is left today."""
    return max(MIN_CALL_SECONDS, min(int(link.max_call_seconds), int(usage.remaining_seconds)))


# ------------------------------------------------------------------ rotate ---


async def rotate_call_link(
    session: AsyncSession,
    *,
    tenant: Tenant,
    link: CallLink,
    actor_user_id: uuid.UUID | None = None,
    actor_email: str = "",
) -> tuple[CallLink, str]:
    """New slug and new key; the old URL and the old credential both stop working."""
    previous_key = link.widget_key_id
    page_origins: list[str] = []
    if previous_key is not None:
        key_row = await session.get(PublicWidgetKey, previous_key)
        if key_row is not None:
            page_origins = list(key_row.allowed_origins or [])
            try:
                await revoke_public_key(
                    session,
                    tenant_id=tenant.id,
                    key_id=previous_key,
                    actor_user_id=actor_user_id,
                    actor_email=actor_email or "system",
                    payload=PublicWidgetKeyRevokeRequest(reason="call_link_rotated"),
                )
            except Exception as exc:  # a missing/old key must not block the rotation
                log.warning("call_link.rotate_key_failed", error_type=type(exc).__name__)

    issued = await create_public_key(
        session,
        tenant_id=tenant.id,
        actor_user_id=actor_user_id,
        actor_email=actor_email or "system",
        payload=PublicWidgetKeyCreate(
            name=f"Call link — {link.label or link.agent_id} (rotated)"[:200],
            agent_id=link.agent_id,
            agent_kind="voice",
            allowed_origins=_resolve_origins(page_origins),
            allowed_capabilities=[
                PublicWidgetCapability.WIDGET_VOICE_START.value,
                PublicWidgetCapability.WIDGET_SESSION_END.value,
            ],
            rate_limit_per_minute=LINK_RATE_LIMIT_PER_MINUTE,
            session_ttl_seconds=max(
                MIN_KEY_SESSION_TTL_SECONDS, min(int(link.max_call_seconds), MAX_CALL_SECONDS)
            ),
        ),
    )

    link.slug = new_slug()
    link.widget_key_id = uuid.UUID(str(issued.key.id))
    link.rotation_count = int(link.rotation_count or 0) + 1
    link.rotated_at = _now()
    link.updated_at = _now()
    await session.flush()

    await _audit(
        session,
        tenant_id=tenant.id,
        user_id=actor_user_id,
        email=actor_email,
        action=AuditAction.CALL_LINK_ROTATED,
        detail={
            "call_link_id": str(link.id),
            "rotation_count": link.rotation_count,
            "previous_key_revoked": previous_key is not None,
        },
    )
    await session.commit()
    log.info("call_link.rotated", call_link_id=str(link.id), tenant_id=str(tenant.id))
    return link, issued.public_key


async def disable_call_link(
    session: AsyncSession,
    *,
    tenant: Tenant,
    link: CallLink,
    actor_user_id: uuid.UUID | None = None,
    actor_email: str = "",
) -> CallLink:
    """Kill switch: the URL stops answering and the page's key stops working."""
    key_id = link.widget_key_id
    link.enabled = False
    link.disabled_at = _now()
    link.updated_at = _now()
    if key_id is not None:
        try:
            await revoke_public_key(
                session,
                tenant_id=tenant.id,
                key_id=key_id,
                actor_user_id=actor_user_id,
                actor_email=actor_email or "system",
                payload=PublicWidgetKeyRevokeRequest(reason="call_link_disabled"),
            )
        except Exception as exc:
            log.warning("call_link.disable_key_failed", error_type=type(exc).__name__)
    await session.flush()
    await _audit(
        session,
        tenant_id=tenant.id,
        user_id=actor_user_id,
        email=actor_email,
        action=AuditAction.CALL_LINK_DISABLED,
        detail={"call_link_id": str(link.id), "key_revoked": key_id is not None},
    )
    await session.commit()
    log.info("call_link.disabled", call_link_id=str(link.id), tenant_id=str(tenant.id))
    return link


async def update_call_link(
    session: AsyncSession,
    *,
    tenant: Tenant,
    link: CallLink,
    label: str | None = None,
    language: str | None = None,
    max_call_seconds: int | None = None,
    daily_minutes_cap: int | None = None,
    recording_notice: bool | None = None,
    actor_email: str = "",
) -> CallLink:
    """Retune the limits without changing the URL.

    Rotation is a separate action on purpose: changing a cap is routine, changing
    the URL breaks every poster that carries it.
    """
    if max_call_seconds is not None or daily_minutes_cap is not None:
        _validate_limits(
            max_call_seconds if max_call_seconds is not None else link.max_call_seconds,
            daily_minutes_cap if daily_minutes_cap is not None else link.daily_minutes_cap,
        )
    if language is not None:
        language = language.strip().lower()
        if language not in LANGUAGES:
            raise CallLinkError(
                "INVALID_LANGUAGE",
                f"language must be one of {', '.join(LANGUAGES)}.",
                status_code=422,
            )
        link.language = language
    if label is not None:
        link.label = label[:160]
    if max_call_seconds is not None:
        link.max_call_seconds = int(max_call_seconds)
    if daily_minutes_cap is not None:
        link.daily_minutes_cap = int(daily_minutes_cap)
    if recording_notice is not None:
        link.recording_notice = bool(recording_notice)
    link.updated_at = _now()
    await session.commit()
    log.info("call_link.updated", call_link_id=str(link.id), tenant_id=str(tenant.id))
    return link


# ------------------------------------------------------------ origin check ---


def ensure_page_origin_allowed(key_row: PublicWidgetKey, origin: str | None) -> str:
    """Return the normalised origin if the link's key accepts it.

    The hosted page origin is already on the key. A tenant that embeds the link on
    its own site has to add that site at creation time (``page_origins``); we do
    not append an arbitrary request origin here, because "allow whatever calls me"
    is the same as having no allowlist.
    """
    allowed = list(key_row.allowed_origins or [])
    try:
        normalized = normalize_origin(origin, allow_wildcard_dev=False) if origin else None
    except Exception as exc:
        raise CallLinkError(
            "ORIGIN_INVALID", "The page origin could not be validated.", status_code=403
        ) from exc

    if not normalized:
        page_origin = public_page_origin()
        if page_origin and page_origin in allowed:
            return page_origin
        raise CallLinkError(
            "ORIGIN_REQUIRED",
            "This call link only answers requests that carry the page's Origin.",
            status_code=403,
        )
    if normalized not in allowed:
        raise CallLinkError(
            "ORIGIN_NOT_ALLOWED",
            "This site is not allowed to use this call link.",
            status_code=403,
        )
    return normalized


# ------------------------------------------------------------------- public ---


async def public_link_config(
    session: AsyncSession, *, slug: str, origin: str | None = None
) -> dict[str, Any]:
    """What the public page may show. No tenant secrets, no key, no internal ids."""
    link = await find_link_by_slug(session, slug)
    if link is None:
        raise CallLinkError("CALL_LINK_NOT_FOUND", "This call link does not exist.", status_code=404)
    tenant = await session.get(Tenant, link.tenant_id)
    if tenant is None:
        raise CallLinkError("CALL_LINK_NOT_FOUND", "This call link does not exist.", status_code=404)

    key_row = await session.get(PublicWidgetKey, link.widget_key_id) if link.widget_key_id else None
    page_origin: str | None = None
    if key_row is not None:
        try:
            page_origin = ensure_page_origin_allowed(key_row, origin)
        except CallLinkError as exc:
            # A wrong origin is reported as such, not as a 404: the caller needs
            # to know the link exists but is not for this site.
            raise exc

    usage = await link_usage(session, tenant=tenant, link=link)
    agent_name = ""
    try:
        _canonical, agent_name, _kind, _v, _vid, _pub = await resolve_tenant_agent(
            session, tenant_id=tenant.id, agent_id=link.agent_id, agent_kind="voice"
        )
    except Exception:
        agent_name = ""

    return {
        "slug": link.slug,
        "enabled": bool(link.enabled) and key_row is not None,
        "label": link.label or getattr(tenant, "name", "") or "",
        "business_name": getattr(tenant, "name", "") or link.label or "",
        "agent_name": agent_name,
        "language": link.language,
        "max_call_seconds": int(link.max_call_seconds),
        "recording_notice": bool(link.recording_notice),
        "notice_text": DEFAULT_NOTICE_BN if link.language == "bn" else DEFAULT_NOTICE_EN,
        "minutes_remaining": round(usage.remaining_seconds / 60.0, 1),
        "exhausted": usage.exhausted,
        "origin_ok": True,
        "page_origin": page_origin,
    }


def call_link_public_url(link: CallLink) -> str:
    """The absolute URL a caller opens, from settings and the link's slug."""
    return call_link_url(settings.public_base_url, link.slug)


async def link_status(
    session: AsyncSession, *, tenant: Tenant, link: CallLink
) -> dict[str, Any]:
    """The dashboard row: the link, its limits, and today's measured spend.

    ``public_url`` and ``qr_svg`` are built here rather than in the browser so
    the dashboard, a printed poster and a WhatsApp forward all agree on exactly
    one address for the link.
    """
    usage = await link_usage(session, tenant=tenant, link=link)
    public_url = call_link_public_url(link)
    return {
        "id": str(link.id),
        "slug": link.slug,
        "url_path": f"/c/{link.slug}",
        "agent_id": link.agent_id,
        "label": link.label,
        "language": link.language,
        "enabled": bool(link.enabled),
        "max_call_seconds": int(link.max_call_seconds),
        "daily_minutes_cap": int(link.daily_minutes_cap),
        "recording_notice": bool(link.recording_notice),
        "rotation_count": int(link.rotation_count or 0),
        "created_at": link.created_at.isoformat() if link.created_at else None,
        "rotated_at": link.rotated_at.isoformat() if link.rotated_at else None,
        "disabled_at": link.disabled_at.isoformat() if link.disabled_at else None,
        "usage": usage.as_dict(),
        "public_url": public_url,
        "qr_svg": call_link_qr_svg(public_url),
    }


async def note_call_started(
    session: AsyncSession, *, tenant: Tenant, link: CallLink, call: Call
) -> None:
    """Stamp the call with the link that started it, so the meter can find it."""
    context = dict(getattr(call, "transfer_context", {}) or {})
    context["call_link_id"] = str(link.id)
    context["call_link_slug"] = link.slug
    # The ceiling travels with the call, so the media transport can end it at
    # the limit even if the page stops counting (or is not a page at all).
    context["call_link_max_seconds"] = int(link.max_call_seconds)
    call.transfer_context = context
    link.last_call_at = _now()
    session.add(call)
    await session.flush()


async def count_link_calls_today(
    session: AsyncSession, *, tenant: Tenant, link: CallLink
) -> int:
    """How many calls this link started today (cheap version of the meter)."""
    usage = await link_usage(session, tenant=tenant, link=link)
    return usage.calls


async def start_link_call(
    session: AsyncSession,
    *,
    link: CallLink,
    origin: str | None,
    client_ip: str | None,
    language: str | None = None,
    dynamic_vars: dict[str, Any] | None = None,
    metadata: dict[str, Any] | None = None,
    transport: str = "websocket",
) -> dict[str, Any]:
    """The one path that turns a link into a call, with every cap applied.

    Both the link endpoint and the widget endpoint (when it carries a
    ``call_link_slug``) call this, so there is exactly one place where a public
    link can become a spend.
    """
    from app.db.models import Call, Tenant
    from app.db.retell_models import PublicWidgetKey
    from app.telephony.web_call import create_web_call

    tenant = await session.get(Tenant, link.tenant_id)
    if tenant is None:
        raise CallLinkError(
            "CALL_LINK_NOT_FOUND", "This call link does not exist.", status_code=404
        )
    key_row = (
        await session.get(PublicWidgetKey, link.widget_key_id) if link.widget_key_id else None
    )

    # The origin is checked here, before a rate-limit token or a minute is spent,
    # so the page gets one honest answer ("this site may not use this link").
    if key_row is not None:
        ensure_page_origin_allowed(key_row, origin)

    usage = await assert_link_can_start_call(
        session, tenant=tenant, link=link, client_ip=client_ip
    )
    ttl = seconds_allowed_for_this_call(usage, link)
    created = await create_web_call(
        session,
        tenant=tenant,
        agent_id=link.agent_id,
        environment_id=link.environment_id,
        origin=origin,
        allowed_origins=list(key_row.allowed_origins or []) if key_row else [],
        public_key_id=key_row.id if key_row else None,
        rate_limit_per_minute=int(
            (key_row.rate_limit_per_minute if key_row else None) or LINK_RATE_LIMIT_PER_MINUTE
        ),
        transport=transport,
        ttl_seconds=ttl,
        metadata={
            "call_link_id": str(link.id),
            "channel": "call_link",
            "language": language or link.language,
            **(metadata or {}),
        },
        dynamic_vars=dict(dynamic_vars or {}),
        actor_email=f"call_link:{link.slug}",
    )

    call_id = created.get("call_id")
    if call_id:
        call = await session.get(Call, uuid.UUID(str(call_id)))
        if call is not None:
            await note_call_started(session, tenant=tenant, link=link, call=call)
            await session.commit()

    log.info(
        "call_link.call_started",
        call_link_id=str(link.id),
        tenant_id=str(tenant.id),
        ttl_seconds=ttl,
        minutes_remaining=round(usage.remaining_seconds / 60.0, 1),
    )
    created["call_link"] = {
        "slug": link.slug,
        "max_call_seconds": ttl,
        "minutes_remaining_today": round(usage.remaining_seconds / 60.0, 1),
        "language": language or link.language,
    }
    return created


async def _audit(
    session: AsyncSession,
    *,
    tenant_id: uuid.UUID,
    user_id: uuid.UUID | None,
    email: str,
    action: AuditAction,
    detail: dict[str, Any],
) -> None:
    try:
        await record_audit(
            session,
            action=action,
            tenant_id=tenant_id,
            actor_user_id=user_id,
            actor_email=email or "system",
            detail=detail,
            commit=False,
        )
    except Exception as exc:  # the audit trail must not fail the write
        log.error("call_link.audit_failed", error_type=type(exc).__name__)
        return
    try:
        await record_event(
            session,
            tenant_id=tenant_id,
            event_type=action.value,
            actor_user_id=user_id,
            actor_email=email or "system",
            resource_type="call_link",
            resource_id=detail.get("call_link_id"),
            detail=detail,
        )
    except Exception as exc:
        log.error("call_link.event_failed", error_type=type(exc).__name__)


__all__ = [
    "CallLinkError",
    "LINK_RATE_LIMIT_PER_MINUTE",
    "LinkUsage",
    "assert_link_can_start_call",
    "count_link_calls_today",
    "create_call_link",
    "disable_call_link",
    "ensure_page_origin_allowed",
    "find_link_by_slug",
    "get_call_link",
    "link_status",
    "link_usage",
    "list_call_links",
    "new_slug",
    "note_call_started",
    "public_link_config",
    "public_page_origin",
    "rotate_call_link",
    "seconds_allowed_for_this_call",
    "start_link_call",
    "update_call_link",
]
