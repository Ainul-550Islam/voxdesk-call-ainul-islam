# File: app/agent/tools/payment_link.py — F12: text the caller a payment link
"""The `send_payment_link` tool: the model names an option, never an amount.

The rule this module exists to enforce
--------------------------------------
A voice agent runs on model output, and model output can be wrong, misheard or
injected. So this tool's arguments contain **no amount, no currency and no
recipient**. The model says which configured option the caller wants; the price is
read from `payment_options`, and the SMS goes to the number that is on the call.
There is no code path here that can charge an arbitrary figure or text an arbitrary
person — not a guard that checks those inputs, but an interface that cannot express
them.

The URL is never returned to the model either. A model holding a URL reads it out
loud, digit by digit, over a phone line. The caller gets it by SMS; the model is
told only that it was sent. (`create_payment_link` returns the URL to its *caller*
— the dashboard endpoint — not into the conversation.)

Order of operations, and why it is this order
---------------------------------------------
1. option resolved from the catalogue (unknown or retired → refusal, nothing else
   happens);
2. an existing link for this call and option is reused, so asking twice does not
   create a second charge;
3. the link is created at the provider, then **committed to the database**, and only
   then texted. If the process dies between the provider and the text, the caller has
   not been told about a link we have no record of; if it dies between the text and
   the status update, the row exists and says `send_failed` while a link is in the
   caller's phone — the safe direction for a support question, since the record
   exists either way.

What "sent" means
-----------------
``sent`` is Twilio accepting the message for delivery, nothing more. It is not
``read``, not ``paid``, and F12 does not write ``paid`` anywhere: only a verified
provider webhook may claim money arrived, and that is not part of this feature.
"""

from __future__ import annotations

import re
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.billing import service as billing_service
from app.billing.base import BillingCapability, BillingProvider, RemotePaymentLink
from app.billing.errors import BillingError
from app.core.logging import log
from app.db.payment_link_models import PaymentLink, PaymentLinkStatus, PaymentOption
from app.telephony import phone

#: The tool name the model calls. Kept in one place so the schema, the contract
#: table and the dispatcher cannot disagree.
TOOL_NAME = "send_payment_link"

#: One call may send this many links. Beyond it, something is wrong with the
#: conversation (or the model is looping), and a caller should not receive a stream
#: of payment links from a business that is presumably not a scam.
MAX_LINKS_PER_CALL = 3

#: Option keys are matched exactly: lower-case, no spaces. A paraphrase the model
#: invents simply does not match, which is the point.
_KEY_PATTERN = re.compile(r"^[a-z0-9][a-z0-9_]{1,47}$")

#: Currencies whose minor unit is the unit itself. Formatting a JPY amount as
#: "1,250.00" is a hundred-fold error in a sentence a caller will act on.
_ZERO_DECIMAL = frozenset(
    {"BIF", "CLP", "DJF", "GNF", "ISK", "JPY", "KMF", "KRW", "PYG", "RWF", "UGX", "VND", "VUV",
     "XAF", "XOF", "XPF"}
)

SEND_PAYMENT_LINK_TOOL_SCHEMA = {
    "type": "function",
    "function": {
        "name": TOOL_NAME,
        "description": (
            "Text the caller a secure payment link for one of the business's "
            "configured payment options. Use this only when the caller has agreed "
            "to pay. You cannot choose the amount or the phone number: the amount "
            "comes from the business's price list and the link goes to the number "
            "the caller is calling from. Say the option name and the amount you "
            "were told, and never claim the payment has been made."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "option": {
                    "type": "string",
                    "description": (
                        "The configured payment option key, exactly as listed for "
                        "this business (for example 'diagnostic_fee')."
                    ),
                },
            },
            "required": ["option"],
        },
    },
}


class PaymentLinkRefusal(Exception):
    """A refusal with a code the caller of this module can branch on."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


@dataclass(frozen=True)
class PaymentLinkOutcome:
    """What one attempt produced. `spoken` is what the agent may say out loud."""

    status: str
    spoken: str
    #: Present for the operator/dashboard path, never handed to the model.
    url: str = ""
    link_id: str = ""
    option_key: str = ""
    amount_minor: int = 0
    currency: str = ""
    reused: bool = False

    def as_tool_result(self) -> dict[str, Any]:
        """The dict the model receives. Deliberately without `url`."""
        return {
            "ok": self.status == PaymentLinkStatus.SENT.value,
            "outcome": "PAYMENT_LINK_SENT" if self.status == "sent" else "PAYMENT_LINK_FAILED",
            "message": self.spoken,
        }

    def as_dict(self) -> dict[str, Any]:
        return {
            "status": self.status,
            "spoken": self.spoken,
            "url": self.url,
            "link_id": self.link_id,
            "option": self.option_key,
            "amount_minor": self.amount_minor,
            "currency": self.currency,
            "reused": self.reused,
        }


def format_amount(amount_minor: int, currency: str) -> str:
    """"1,250.00 USD" — or "1,250 JPY" for a currency with no minor unit."""
    code = (currency or "").strip().upper()
    if code in _ZERO_DECIMAL:
        return f"{amount_minor:,} {code}"
    whole, minor = divmod(int(amount_minor), 100)
    return f"{whole:,}.{minor:02d} {code}"


def normalize_option_key(raw: str) -> str:
    """Lower-case and strip; anything unusual is refused rather than repaired."""
    key = (raw or "").strip().lower()
    if not _KEY_PATTERN.fullmatch(key):
        raise PaymentLinkRefusal(
            "invalid_option", "That payment option is not one I can use."
        )
    return key


def idempotency_key(tenant_id: uuid.UUID, call_id: uuid.UUID | None, option_key: str) -> str:
    """One link per (tenant, call, option). The database enforces it too."""
    return f"payment-link:{tenant_id}:{call_id or 'no-call'}:{option_key}"


async def configured_options(
    session: AsyncSession, tenant_id: uuid.UUID
) -> list[dict[str, Any]]:
    """Active options for a tenant, as plain dicts, sorted by key.

    The call path uses this twice: to decide whether to advertise the tool at all
    (offering "I can text you a payment link" and then refusing is a promise the
    business cannot keep), and to name the options and their prices in the tool's
    description so the model states the same figure the charge will use instead of
    guessing one.
    """
    rows = (
        await session.execute(
            select(PaymentOption)
            .where(PaymentOption.tenant_id == tenant_id, PaymentOption.active.is_(True))
            .order_by(PaymentOption.key)
        )
    ).scalars().all()
    return [
        {
            "key": row.key,
            "label": row.label,
            "amount_minor": int(row.amount_minor),
            "currency": row.currency,
            "amount_text": format_amount(int(row.amount_minor), row.currency),
        }
        for row in rows
    ]


async def configured_keys(session: AsyncSession, tenant_id: uuid.UUID) -> list[str]:
    """Just the keys — a convenience wrapper over `configured_options`."""
    return [option["key"] for option in await configured_options(session, tenant_id)]


async def _load_option(
    session: AsyncSession, tenant_id: uuid.UUID, key: str
) -> PaymentOption:
    option = (
        await session.execute(
            select(PaymentOption).where(
                PaymentOption.tenant_id == tenant_id,
                PaymentOption.key == key,
                PaymentOption.active.is_(True),
            )
        )
    ).scalars().first()
    if option is None:
        # The caller hears a generic sentence. The tenant's price list is not
        # something a stranger on the phone gets to enumerate.
        raise PaymentLinkRefusal(
            "unknown_option", "I'm not able to take that payment on this call."
        )
    return option


async def _links_for_call(session: AsyncSession, tenant_id: uuid.UUID, call_id: uuid.UUID) -> int:
    return int(
        (
            await session.execute(
                select(func.count(PaymentLink.id)).where(
                    PaymentLink.tenant_id == tenant_id, PaymentLink.call_id == call_id
                )
            )
        ).scalar_one()
    )


async def _existing_link(
    session: AsyncSession, tenant_id: uuid.UUID, key: str
) -> PaymentLink | None:
    return (
        await session.execute(
            select(PaymentLink).where(
                PaymentLink.tenant_id == tenant_id, PaymentLink.idempotency_key == key
            )
        )
    ).scalars().first()


async def create_payment_link(
    session: AsyncSession,
    *,
    tenant: Any,
    call: Any | None,
    option_key: str,
    provider: BillingProvider | None = None,
    send_sms_fn: Callable[[str, str], Awaitable[bool]] | None = None,
    now: datetime | None = None,
) -> PaymentLinkOutcome:
    """Create (or reuse) one link and text it to the caller.

    Raises :class:`PaymentLinkRefusal` for anything the business should not do and
    returns an outcome with ``status='failed'`` for anything the provider could not
    do. Both are ordinary, expected answers — neither is an exception the call path
    has to catch to stay alive.
    """
    key = normalize_option_key(option_key)
    tenant_uuid = tenant.id
    option = await _load_option(session, tenant_uuid, key)
    # Plain values, captured once. `session.rollback()` expires every ORM instance in
    # the session, and reading an expired attribute is *synchronous* IO — which under
    # asyncio raises MissingGreenlet. Every use below reads these locals instead.
    option_id = option.id
    option_label = str(option.label)
    amount_minor = int(option.amount_minor)
    currency_code = str(option.currency)
    amount_text = format_amount(amount_minor, currency_code)

    if call is None:
        raise PaymentLinkRefusal(
            "no_call", "There is no call to send that to."
        )
    to_number = phone.try_normalize(getattr(call, "from_number", None))
    if to_number is None:
        # A withheld or malformed caller id. Without a destination there is nothing
        # to send, and asking the model for a number would be asking the caller's
        # word for it, which is exactly the interface this tool refuses to have.
        raise PaymentLinkRefusal(
            "no_destination", "I can't text this number, so I can't send a payment link."
        )
    if not getattr(tenant, "sms_enabled", True):
        raise PaymentLinkRefusal(
            "sms_disabled", "Text messages are switched off for this business."
        )

    call_id = getattr(call, "id", None)
    dedupe = idempotency_key(tenant_uuid, call_id, key)

    existing = await _existing_link(session, tenant_uuid, dedupe)
    if existing is not None and existing.status == PaymentLinkStatus.SENT.value:
        # The same request, twice. One link, one SMS, and the caller hears the same
        # sentence — a retried tool call must not charge twice.
        return PaymentLinkOutcome(
            status=PaymentLinkStatus.SENT.value,
            spoken=f"I've already texted you the {option_label} link for {amount_text}.",
            url=existing.url,
            link_id=str(existing.id),
            option_key=key,
            amount_minor=int(existing.amount_minor),
            currency=existing.currency,
            reused=True,
        )

    if call_id is not None and await _links_for_call(session, tenant_uuid, call_id) >= MAX_LINKS_PER_CALL:
        raise PaymentLinkRefusal(
            "too_many_links",
            "I've sent all the payment links I can on this call — someone will follow up.",
        )

    client = provider or billing_service.adapter()
    if not client.supports(BillingCapability.PAYMENT_LINK):
        raise PaymentLinkRefusal(
            "provider_unsupported",
            "I can't take a card payment on this call. Someone will call you back to arrange it.",
        )

    moment = now or datetime.now(timezone.utc)
    try:
        remote: RemotePaymentLink = await client.create_payment_link(
            amount_minor=amount_minor,
            currency=currency_code,
            description=f"{tenant.name}: {option_label}"[:250],
            tenant_id=str(tenant_uuid),
            metadata={
                "voxdesk_call_id": str(call_id or ""),
                "voxdesk_option": key,
                "voxdesk_option_id": str(option_id),
            },
            idempotency_key=dedupe,
        )
    except BillingError as exc:
        # The provider's message can quote the API key's last characters or a
        # request id; only the class name is logged.
        log.error(
            "payment_link.provider_failed",
            tenant_id=str(tenant_uuid),
            provider=getattr(client, "name", "?"),
            error=type(exc).__name__,
        )
        row = PaymentLink(
            tenant_id=tenant_uuid,
            call_id=call_id,
            option_id=option_id,
            option_key=key,
            label=option_label,
            amount_minor=amount_minor,
            currency=currency_code,
            provider=str(getattr(client, "name", "")),
            status=PaymentLinkStatus.FAILED.value,
            idempotency_key=dedupe,
        )
        session.add(row)
        await session.commit()
        return PaymentLinkOutcome(
            status=PaymentLinkStatus.FAILED.value,
            spoken="I couldn't create the payment link. Someone will call you back.",
            link_id=str(row.id),
            option_key=key,
            amount_minor=int(option.amount_minor),
            currency=option.currency,
        )

    row = existing or PaymentLink(
        tenant_id=tenant_uuid,
        call_id=call_id,
        option_id=option_id,
        option_key=key,
        label=option_label,
        amount_minor=amount_minor,
        currency=currency_code,
        idempotency_key=dedupe,
    )
    row.provider = str(getattr(client, "name", ""))
    row.external_id = remote.external_id
    row.url = remote.url
    row.status = PaymentLinkStatus.SEND_FAILED.value
    session.add(row)
    # Committed *before* the text: the caller must never receive a link we hold no
    # record of.
    try:
        await session.commit()
    except IntegrityError:
        # Two tool calls for the same (tenant, call, option) raced past the read
        # above. The unique index decides the winner, and this attempt must not text
        # a second copy of a link the other worker is already sending.
        #
        # Nothing is re-read here on purpose: the rejected instance is still bound
        # to this session, and the obvious follow-up SELECT auto-flushes it, which
        # raises MissingGreenlet under aiosqlite instead of the constraint error we
        # just handled. The conservative sentence below is also the true one — the
        # other attempt owns the row, and the caller will receive exactly one text.
        await session.rollback()
        log.info("payment_link.race_lost", tenant_id=str(tenant_uuid), option=key)
        return PaymentLinkOutcome(
            # Never stored: this status is the answer to "what happened to *this*
            # attempt", and no row was written by it.
            status="already_sending",
            spoken="That link is already on its way — nothing more to do.",
            option_key=key,
            amount_minor=amount_minor,
            currency=currency_code,
            reused=True,
        )

    sender = send_sms_fn
    if sender is None:
        from app.integrations.notifications import send_sms as sender  # type: ignore[assignment]

    body = (
        f"{tenant.name}: {option_label} — {amount_text}. "
        f"Pay securely here: {remote.url}"
    )
    try:
        delivered = await sender(to_number, body)
    except Exception as exc:  # noqa: BLE001 - a gateway error may not break the call
        log.error("payment_link.sms_failed", error=type(exc).__name__)
        delivered = False

    if delivered:
        row.status = PaymentLinkStatus.SENT.value
        row.sent_at = moment
        await session.commit()
        log.info(
            "payment_link.sent",
            tenant_id=str(tenant_uuid),
            option=key,
            provider=row.provider,
            amount_minor=amount_minor,
            currency=currency_code,
        )
        return PaymentLinkOutcome(
            status=PaymentLinkStatus.SENT.value,
            spoken=f"I've texted you a secure link for {option_label} — {amount_text}.",
            url=remote.url,
            link_id=str(row.id),
            option_key=key,
            amount_minor=amount_minor,
            currency=currency_code,
        )

    await session.commit()
    return PaymentLinkOutcome(
        status=PaymentLinkStatus.SEND_FAILED.value,
        # The link exists but the caller has nothing to click. Saying "sent" here
        # would be a lie the caller discovers by never receiving a text.
        spoken=(
            "I created the link but the text didn't go through. "
            "Someone will send it to you another way."
        ),
        url=remote.url,
        link_id=str(row.id),
        option_key=key,
        amount_minor=amount_minor,
        currency=currency_code,
    )


__all__ = [
    "MAX_LINKS_PER_CALL",
    "SEND_PAYMENT_LINK_TOOL_SCHEMA",
    "TOOL_NAME",
    "PaymentLinkOutcome",
    "PaymentLinkRefusal",
    "configured_keys",
    "configured_options",
    "create_payment_link",
    "format_amount",
    "idempotency_key",
    "normalize_option_key",
]
