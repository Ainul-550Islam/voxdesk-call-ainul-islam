"""WhatsApp voice calls: address parsing and the transfer rules that follow.

Twilio delivers a WhatsApp voice call to the same ``/telephony/voice`` webhook as
a phone call, with one difference that matters: both ``From`` and ``To`` carry
the ``whatsapp:`` prefix (``whatsapp:+8801XXXXXXXXX``). See
https://www.twilio.com/docs/voice/whatsapp-business-calling — the guide's own
call-creation examples use exactly that addressing.

Two rules follow from Meta's platform, and both are enforced here rather than in
each caller:

1. **A WhatsApp call can never be joined to the PSTN.** Twilio rejects such a
   call outright ("Calls to WhatsApp destinations cannot be connected to Public
   Switched Telephone Network (PSTN) endpoints"), so asking it to dial
   ``+8801...`` while a WhatsApp caller is on the line is a guaranteed dead end
   — and, worse, the caller hears silence after being told "connecting you".
   The transfer paths therefore ask :func:`allowed_transfer_targets` first and
   offer a callback instead.
2. **Addresses are still E.164 underneath.** Tenant resolution, contact lookup
   and do-not-call checks must see ``+8801...``, not ``whatsapp:+8801...``, or
   every one of them silently misses.

This module is pure: no database, no Twilio client, no I/O — so the rules can be
asserted directly and reused by both transfer paths.
"""

from __future__ import annotations

from typing import Final

from app.telephony import phone

#: Twilio's addressing scheme for a WhatsApp endpoint.
WHATSAPP_SCHEME: Final = "whatsapp:"

#: The channels a call can arrive on (mirrors ``app.db.models.CALL_CHANNELS``).
CHANNEL_PHONE: Final = "phone"
CHANNEL_WEB: Final = "web"
CHANNEL_WHATSAPP: Final = "whatsapp"

#: How a transfer destination is dialled. ``softphone`` is a browser agent
#: (``client:...``), ``sip`` a SIP URI, ``extension`` a tenant directory entry
#: that resolves to an internal number, and ``pstn`` a public phone number.
TARGET_PSTN: Final = "pstn"
TARGET_SOFT_PHONE: Final = "softphone"
TARGET_SIP: Final = "sip"
TARGET_EXTENSION: Final = "extension"

ALL_TARGETS: Final = frozenset({TARGET_PSTN, TARGET_SOFT_PHONE, TARGET_SIP, TARGET_EXTENSION})
#: WhatsApp calls may reach an agent or an internal system, never a phone line.
WHATSAPP_TARGETS: Final = frozenset({TARGET_SOFT_PHONE, TARGET_SIP})

#: Spoken when a WhatsApp caller asks for a phone number. Offered as a callback
#: instead of a transfer that Twilio would reject.
PSTN_REFUSAL_EN: Final = (
    "I can't put a WhatsApp call through to a normal phone number — WhatsApp "
    "doesn't allow that. I can take your number and have a colleague call you "
    "right back. Would that work?"
)
PSTN_REFUSAL_BN: Final = (
    "WhatsApp কল থেকে সাধারণ ফোন নম্বরে লাইন দেওয়া যায় না — WhatsApp সেটা "
    "দেয় না। আপনার নম্বরটা নিতে পারি, সহকর্মী এখনই ফোন করে নেবেন। ঠিক আছে?"
)


class InvalidWhatsAppAddress(ValueError):
    """A ``whatsapp:`` address whose number cannot be dialled."""


def has_whatsapp_scheme(value: str | None) -> bool:
    return str(value or "").strip().lower().startswith(WHATSAPP_SCHEME)


def strip_whatsapp_prefix(value: str | None) -> str:
    """``whatsapp:+8801...`` -> ``+8801...``; anything else is returned as-is.

    Idempotent, and deliberately not a normaliser: it removes the scheme only,
    so a caller that already holds E.164 keeps it byte-for-byte.
    """
    text = str(value or "").strip()
    if has_whatsapp_scheme(text):
        return text[len(WHATSAPP_SCHEME) :].strip()
    return text


def parse_whatsapp_address(value: str | None) -> str | None:
    """Return the E.164 number inside a WhatsApp address, or ``None``.

    ``None`` means "this is not a WhatsApp address", which is a perfectly normal
    answer for a PSTN call. A value that *claims* to be one but has no dialable
    number raises :class:`InvalidWhatsAppAddress`: guessing a number here would
    attach a stranger to somebody else's contact record.
    """
    text = str(value or "").strip()
    if not has_whatsapp_scheme(text):
        return None
    body = text[len(WHATSAPP_SCHEME) :].strip()
    try:
        return phone.normalize(body)
    except phone.InvalidPhoneNumber as exc:
        raise InvalidWhatsAppAddress(
            f"{text!r} is not a dialable WhatsApp address"
        ) from exc


def format_whatsapp_address(e164: str | None) -> str | None:
    """``+8801...`` -> ``whatsapp:+8801...``; ``None`` for an empty value."""
    number = phone.try_normalize(e164)
    if number is None:
        return None
    return f"{WHATSAPP_SCHEME}{number}"


def is_whatsapp_call(
    *,
    channel: str | None = None,
    from_address: str | None = None,
    to_address: str | None = None,
) -> bool:
    """Whether this call is a WhatsApp voice call.

    The stored ``channel`` is authoritative once a Call row exists. Before the
    row exists (the webhook's first decision) the addresses decide, and either
    side carrying the scheme is enough: Twilio sets the prefix on both legs, but
    a half-prefixed payload must not be mistaken for PSTN.
    """
    if (channel or "").strip().lower() == CHANNEL_WHATSAPP:
        return True
    return has_whatsapp_scheme(from_address) or has_whatsapp_scheme(to_address)


def transfer_target_kind(raw: str | None) -> str:
    """Classify a transfer destination as it will be dialled.

    Kept consistent with ``app.telephony.transfer_service.parse_transfer_destination``
    so the rule cannot drift from what the provider is actually asked to dial.
    """
    text = str(raw or "").strip()
    if not text:
        return TARGET_PSTN
    lowered = text.lower()
    if lowered.startswith("client:"):
        return TARGET_SOFT_PHONE
    if lowered.startswith(("sip:", "sips:")):
        return TARGET_SIP
    if text.isdigit() and 2 <= len(text) <= 6:
        # A bare short number is a tenant extension, resolved to an internal
        # number by `parse_transfer_destination`. It is not a public phone line.
        return TARGET_EXTENSION
    return TARGET_PSTN


def allowed_transfer_targets(channel: str | None = None) -> frozenset[str]:
    """Which destination kinds this call may be transferred to.

    A WhatsApp call: browser softphone and SIP only. Everything else (phone,
    web, unknown) keeps the full set it has always had.
    """
    if (channel or "").strip().lower() == CHANNEL_WHATSAPP:
        return WHATSAPP_TARGETS
    return ALL_TARGETS


def transfer_allowed(channel: str | None, destination: str | None) -> bool:
    return transfer_target_kind(destination) in allowed_transfer_targets(channel)


def pstn_transfer_refusal(language: str | None = None) -> str:
    """The polite fallback for a refused WhatsApp -> PSTN transfer."""
    return PSTN_REFUSAL_BN if (language or "").strip().lower().startswith("bn") else PSTN_REFUSAL_EN


def refusal_kind(channel: str | None, destination: str | None) -> str | None:
    """A stable, loggable reason when this destination is refused, else ``None``.

    ``whatsapp_pstn_transfer`` is what the transfer services store in
    ``Call.transfer_error`` and what the tool result reports to the model, so the
    refusal is visible in the call record instead of only in the prompt.
    """
    if transfer_allowed(channel, destination):
        return None
    return "whatsapp_pstn_transfer"
