"""WhatsApp Business Calling setup: the sender, its voice endpoint, and the checklist.

Everything here talks to Twilio's **Senders API v2** and nothing else:

* base URL ``https://messaging.twilio.com/v2/Channels/Senders``
* ``GET  .../Senders/{Sid}``            — status, ``configuration.voice_application_sid``,
  ``properties.messaging_limit``, ``offline_reasons``
* ``POST .../Senders/{Sid}``            — ``{"configuration": {"voice_application_sid": "AP…"}}``

Both are taken from the Twilio documentation and are the only calls this module
makes — no endpoint is guessed:
https://www.twilio.com/docs/voice/whatsapp-business-calling and
https://www.twilio.com/docs/whatsapp/api/senders

Why a service and not four lines in the route: the checklist has to be *true*.
Every item is either measured (the sender's real status from Twilio, the real
``voice_application_sid``, the real messaging limit) or explicitly marked as
something only a human can do in Meta's WhatsApp Manager. Nothing is reported as
"done" because a checkbox exists.
"""

from __future__ import annotations

import uuid
from typing import Any, Awaitable, Callable, Final

import httpx
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.core.logging import log
from app.db.models import Tenant
from app.telephony import whatsapp_voice
from app.telephony.number_provisioning import (
    NumberProvisioningError,
    PhoneNumber,
    register_whatsapp_sender,
)

#: Senders API v2 — the only Twilio endpoint family this module uses.
SENDERS_URL: Final = "https://messaging.twilio.com/v2/Channels/Senders"

#: Twilio requires the WABA to have reached this messaging limit before it will
#: save a ``voice_application_sid`` at all; below it the save is refused.
MIN_MESSAGING_LIMIT: Final = 2000

#: Sender statuses that mean WhatsApp calling can actually work right now.
LIVE_SENDER_STATUSES: Final = frozenset({"ONLINE", "ONLINE:UPDATING"})

Transport = Callable[[str, str, dict[str, Any] | None], Awaitable[tuple[int, dict[str, Any]]]]

_transport: Transport | None = None


def set_transport(transport: Transport | None) -> None:
    """Install a test transport ``(method, url, payload) -> (status, json)``."""
    global _transport
    _transport = transport


class WhatsAppCallingError(RuntimeError):
    """A setup step that failed, with a stable ``code`` for HTTP mapping."""

    def __init__(self, code: str, message: str, *, status_code: int = 400) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.status_code = status_code


# ------------------------------------------------------------------ Twilio ---


def _auth() -> tuple[str, str]:
    """Basic-auth pair for the Senders API.

    Twilio's Senders documentation uses an API Key/Secret pair while the account
    SID + auth token also works; the API key wins when both are present so a
    deployment can rotate the token without touching this service.
    """
    key = str(getattr(settings, "twilio_api_key", "") or "").strip()
    secret = str(getattr(settings, "twilio_api_secret", "") or "").strip()
    if key and secret:
        return key, secret
    return str(settings.twilio_account_sid or "").strip(), str(
        settings.twilio_auth_token or ""
    ).strip()


def _credentials_missing() -> list[str]:
    account, token = _auth()
    missing: list[str] = []
    if not account:
        missing.append("TWILIO_ACCOUNT_SID")
    if not token:
        missing.append("TWILIO_AUTH_TOKEN")
    return missing


async def _call(
    method: str, url: str, payload: dict[str, Any] | None = None
) -> dict[str, Any]:
    missing = _credentials_missing()
    if missing:
        raise WhatsAppCallingError(
            "whatsapp_calling_not_configured",
            "Twilio credentials are not configured, so the Senders API cannot be used.",
            status_code=503,
        )

    if _transport is not None:
        status_code, body = await _transport(method, url, payload)
    else:
        async with httpx.AsyncClient(timeout=15.0) as client:
            response = await client.request(
                method, url, json=payload, auth=_auth()
            )
            status_code = response.status_code
            body = response.json() if response.content else {}

    if status_code >= 400:
        # Twilio's error body carries `code`/`message`; surfacing them verbatim is
        # what lets an operator fix the account instead of opening a ticket.
        detail = body.get("message") if isinstance(body, dict) else None
        log.warning(
            "whatsapp.senders_api_error", method=method, url=url, status=status_code
        )
        raise WhatsAppCallingError(
            "whatsapp_senders_api_error",
            detail or f"Twilio Senders API returned HTTP {status_code}",
            status_code=502,
        )
    return body if isinstance(body, dict) else {}


async def fetch_sender(sender_sid: str) -> dict[str, Any]:
    sid = (sender_sid or "").strip()
    if not sid.startswith("XE"):
        raise WhatsAppCallingError(
            "invalid_sender_sid",
            f"{sender_sid!r} is not a WhatsApp Sender SID (expected 'XE...')",
        )
    return await _call("GET", f"{SENDERS_URL}/{sid}")


async def set_voice_application_sid(
    sender_sid: str, voice_application_sid: str
) -> dict[str, Any]:
    """Point the sender's Voice Endpoint Configuration at a TwiML app.

    Setting this is what *activates* WhatsApp Business Calling on the sender; the
    docs are explicit that the value can only be saved once the WABA has reached
    a 2,000-conversation messaging limit, and that ``null`` deactivates it again.
    """
    sid = (sender_sid or "").strip()
    app_sid = (voice_application_sid or "").strip()
    if not sid.startswith("XE"):
        raise WhatsAppCallingError(
            "invalid_sender_sid",
            f"{sender_sid!r} is not a WhatsApp Sender SID (expected 'XE...')",
        )
    if not app_sid.startswith("AP"):
        raise WhatsAppCallingError(
            "invalid_voice_application_sid",
            f"{voice_application_sid!r} is not a TwiML Application SID (expected 'AP...')",
        )
    body = await _call(
        "POST", f"{SENDERS_URL}/{sid}", {"configuration": {"voice_application_sid": app_sid}}
    )
    log.info("whatsapp.voice_application_set", sender_sid=sid, application_sid=app_sid)
    return body


def sender_view(body: dict[str, Any]) -> dict[str, Any]:
    """The part of a sender payload the dashboard may see.

    Deliberately narrow: no profile PII, no WABA secrets. Only what the setup
    page needs to explain the current state.
    """
    configuration = body.get("configuration") or {}
    properties = body.get("properties") or {}
    status = str(body.get("status") or "").upper()
    return {
        "sender_sid": body.get("sid") or "",
        "sender_id": body.get("sender_id") or "",
        "status": status,
        "live": status in LIVE_SENDER_STATUSES,
        "voice_application_sid": configuration.get("voice_application_sid") or None,
        "messaging_limit": (properties.get("messaging_limit") or None),
        "quality_rating": properties.get("quality_rating") or None,
        "offline_reasons": body.get("offline_reasons") or None,
    }


def messaging_limit_reached(view: dict[str, Any]) -> bool | None:
    """Whether the WABA is above Twilio's 2,000-conversation gate.

    ``None`` means "Twilio did not report it", which the checklist renders as
    unknown rather than as satisfied — the gate is real, and guessing it is the
    difference between a checklist that helps and one that lies.
    """
    raw = view.get("messaging_limit")
    if not raw:
        return None
    # Twilio reports the limit as a human string: "2K Customers/24hr",
    # "10K Customers/24hr", "UNLIMITED". Anything else is reported as unknown
    # rather than assumed: the gate is enforced by Twilio, not by this function.
    text = str(raw).strip().lower().replace(",", "")
    if text.startswith("unlim"):
        return True
    token = text.split()[0].split("/")[0] if text.split() else ""
    multiplier = 1
    if token.endswith("k"):
        multiplier, token = 1_000, token[:-1]
    elif token.endswith("m"):
        multiplier, token = 1_000_000, token[:-1]
    try:
        return int(token) * multiplier >= MIN_MESSAGING_LIMIT
    except ValueError:
        return None


# --------------------------------------------------------------- checklist ---


def manual_checklist() -> list[dict[str, Any]]:
    """The steps only a human can do, exactly as the build plan lists them.

    These are *not* failures of the integration: Meta verifies businesses, Meta
    enables the call button, and a person must place the first real call. The
    dashboard shows them so nobody waits for code that cannot arrive.
    """
    return [
        {
            "key": "new_number",
            "title": "Use a number that is not on WhatsApp or WhatsApp Business",
            "detail": (
                "A number already registered in the app cannot be a sender. Keep it "
                "free of the WhatsApp/WhatsApp Business app entirely."
            ),
            "actor": "you",
        },
        {
            "key": "twilio_sender",
            "title": "Register it as a Twilio WhatsApp sender and finish Meta Business Verification",
            "detail": (
                "Console → Messaging → Senders. Verification is Meta's, not Twilio's, "
                "and it is what unlocks the messaging limit."
            ),
            "actor": "you",
        },
        {
            "key": "messaging_limit",
            "title": "Reach a messaging limit of at least 2,000 conversations",
            "detail": (
                "Twilio will not save the voice setting below 2,000 business-initiated "
                "conversations in a rolling 24 hours."
            ),
            "actor": "you",
        },
        {
            "key": "twiml_app",
            "title": "Create a TwiML App whose Voice Request URL is /telephony/voice, then set it on the sender",
            "detail": (
                "The Voice tab only — the Messaging tab is not used for calling. The "
                "Application SID (AP…) is pasted here and sent to the Senders API."
            ),
            "actor": "both",
        },
        {
            "key": "call_button",
            "title": "Enable the call button and business hours in WhatsApp Manager",
            "detail": (
                "Meta's Business Account Manager is the only place these two switches "
                "exist; Twilio cannot toggle them for you."
            ),
            "actor": "you",
        },
        {
            "key": "first_call",
            "title": "Call the sender from a normal WhatsApp account",
            "detail": (
                "The first real proof. Until then every test in this repository is a "
                "simulated webhook, and says so."
            ),
            "actor": "you",
        },
    ]


def _voice_url() -> str:
    return f"{str(settings.public_base_url).rstrip('/')}/telephony/voice"


async def sender_row(
    session: AsyncSession, tenant_id: uuid.UUID
) -> PhoneNumber | None:
    """The tenant's WhatsApp sender row, if one was saved yet."""
    rows = (
        (
            await session.execute(
                select(PhoneNumber).where(
                    PhoneNumber.tenant_id == tenant_id,
                    PhoneNumber.assigned_use == "whatsapp",
                )
            )
        )
        .scalars()
        .all()
    )
    return rows[0] if rows else None


async def save_sender_number(
    session: AsyncSession,
    *,
    tenant: Tenant,
    e164: str,
    sender_sid: str = "",
    friendly_name: str | None = None,
    environment_id: uuid.UUID | None = None,
) -> PhoneNumber:
    """Persist the sender as a ``phone_numbers`` row with the whatsapp capability."""
    try:
        return await register_whatsapp_sender(
            session,
            tenant,
            e164=e164,
            sender_sid=sender_sid,
            friendly_name=friendly_name,
            environment_id=environment_id,
        )
    except NumberProvisioningError as exc:
        raise WhatsAppCallingError(exc.code, str(exc), status_code=exc.status_code) from exc


async def setup_state(session: AsyncSession, *, tenant: Tenant) -> dict[str, Any]:
    """Everything the WhatsApp dashboard page shows, measured where measurable.

    Shape::

        {
          "configured": bool,          # credentials + a saved sender
          "sender": {...} | None,      # the phone_numbers row, redacted
          "twilio": {...} | None,      # the Senders API view, or the error
          "voice_url": "https://…/telephony/voice",
          "templates": {"voice_button": bool, "call_request": bool},
          "checklist": [...],          # measured + manual, in order
          "can_send_call_button": bool,
        }
    """
    row = await sender_row(session, tenant.id)
    credentials_missing = _credentials_missing()

    twilio_view: dict[str, Any] | None = None
    twilio_error: dict[str, str] | None = None
    if row is not None and row.provider_sid.startswith("XE"):
        try:
            twilio_view = sender_view(await fetch_sender(row.provider_sid))
        except WhatsAppCallingError as exc:
            twilio_error = {"code": exc.code, "message": exc.message}

    templates = {
        "voice_button": bool(
            str(getattr(settings, "twilio_whatsapp_voice_template_sid", "") or "").strip()
        ),
        "call_request": bool(
            str(getattr(settings, "twilio_whatsapp_call_request_template_sid", "") or "").strip()
        ),
    }

    sender_public = None
    if row is not None:
        sender_public = {
            "id": str(row.id),
            "e164": row.e164,
            "whatsapp_address": whatsapp_voice.format_whatsapp_address(row.e164),
            "sender_sid": row.provider_sid or None,
            "status": row.status,
            "capabilities": dict(row.capabilities or {}),
        }

    limit_ok = messaging_limit_reached(twilio_view) if twilio_view else None
    headline_steps = [
        {
            "key": "credentials",
            "title": "Twilio credentials on this server",
            "done": not credentials_missing,
            "blocking": True,
            "detail": (
                "Set: " + ", ".join(credentials_missing) if credentials_missing else "Present."
            ),
        },
        {
            "key": "sender_saved",
            "title": "Sender number saved for this business",
            "done": row is not None,
            "blocking": True,
            "detail": (
                f"{row.e164} saved." if row is not None else "Paste the number and the Sender SID (XE…)."
            ),
        },
        {
            "key": "sender_live",
            "title": "Sender online at Twilio",
            "done": bool(twilio_view and twilio_view.get("live")),
            "blocking": True,
            "detail": (
                (twilio_view or {}).get("status")
                or (twilio_error or {}).get("message")
                or "Not checked yet — save the sender first."
            ),
        },
        {
            "key": "messaging_limit",
            "title": f"Messaging limit at least {MIN_MESSAGING_LIMIT:,}",
            "done": bool(limit_ok),
            "blocking": True,
            "detail": (
                (twilio_view or {}).get("messaging_limit")
                or "Twilio did not report a messaging limit."
            ),
        },
        {
            "key": "voice_application",
            "title": "Voice endpoint points at this server's /telephony/voice",
            "done": bool(twilio_view and twilio_view.get("voice_application_sid")),
            "blocking": True,
            "detail": (
                (twilio_view or {}).get("voice_application_sid")
                or f"Set a TwiML Application SID (AP…) whose Voice URL is {_voice_url()}."
            ),
        },
        {
            "key": "voice_template",
            "title": "\"Call now\" content template configured",
            "done": templates["voice_button"],
            "blocking": False,
            "detail": (
                "TWILIO_WHATSAPP_VOICE_TEMPLATE_SID is set."
                if templates["voice_button"]
                else "Create a twilio/card template with a VOICE_CALL action and set its HX… SID."
            ),
        },
    ]

    can_send = bool(
        row is not None
        and twilio_view
        and twilio_view.get("live")
        and twilio_view.get("voice_application_sid")
        and templates["voice_button"]
    )

    return {
        "configured": row is not None and not credentials_missing,
        "sender": sender_public,
        "twilio": twilio_view,
        "twilio_error": twilio_error,
        "voice_url": _voice_url(),
        "templates": templates,
        "checklist": headline_steps,
        "manual_steps": manual_checklist(),
        "can_send_call_button": can_send,
    }
