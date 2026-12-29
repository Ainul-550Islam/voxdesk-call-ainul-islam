"""The ``send_payment_link`` tool: a bKash link by SMS, reported truthfully.

Three rules, and they are the whole design:

1. **Verified caller only.** This is a :data:`SENSITIVE_TOOLS` member, so the
   dispatcher refuses it until ``verify_caller`` has succeeded on this call.
   Sending a payment link to whoever happens to be on the line is how money is
   stolen politely.
2. **The SMS is gated.** The body goes through
   :func:`app.trust.payments.build_link_message`, which fails closed if it would
   ask for a PIN or an OTP, and through the same truth gate the rest of the
   trust layer uses.
3. **The agent only says "paid" after the provider says so.** This tool reports
   ``link_sent`` — nothing more. Settlement arrives through the verified webhook
   (``app.trust.payments.handle_callback``), which settles a promise only on a
   completed transaction with a matching amount and a real ``trxID``.

If bKash is not configured the tool refuses; it never invents a link.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Awaitable, Callable

from app.trust import payments as trust_payments

#: Schema advertised to the model. Kept next to the implementation so the two
#: cannot drift: a tool the model can call but the dispatcher cannot route is a
#: worse bug than a missing tool.
SEND_PAYMENT_LINK_TOOL_SCHEMA = {
    "type": "function",
    "function": {
        "name": "send_payment_link",
        "description": (
            "Text the caller a bKash payment link for an amount they agreed to. "
            "Only after the caller has been verified. NEVER ask for or accept a "
            "PIN, OTP or card number on the phone — the caller pays on the bKash "
            "page. Do not tell the caller the payment is complete: the link has "
            "only been sent."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "amount_bdt": {
                    "type": "number",
                    "description": "Amount in Bangladeshi taka, agreed with the caller.",
                },
                "note": {
                    "type": "string",
                    "description": "Optional short reference, e.g. 'invoice 1042'.",
                },
            },
            "required": ["amount_bdt"],
        },
    },
}


@dataclass(frozen=True)
class PaymentLinkResult:
    """What the tool hands back to the model, and therefore to the caller."""

    ok: bool
    status: str
    message: str
    intent_id: str = ""
    checkout_url: str = ""
    amount_bdt: float = 0.0

    def as_tool_result(self) -> dict[str, Any]:
        # `checkout_url` is returned so the agent can repeat it if the SMS is
        # late, but `status` is what limits what it may claim.
        return {
            "ok": self.ok,
            "status": self.status,
            "message": self.message,
            "intent_id": self.intent_id,
            "checkout_url": self.checkout_url,
            "amount_bdt": self.amount_bdt,
        }


def _money(amount: Any) -> float:
    try:
        value = float(str(amount).replace(",", "").replace("৳", "").strip())
    except (TypeError, ValueError):
        raise ValueError("amount_bdt is not a number") from None
    if value <= 0:
        raise ValueError("amount_bdt must be greater than zero")
    return round(value, 2)


async def create_and_send_payment_link(
    session,
    *,
    tenant_id,
    caller_number: str,
    amount_bdt: Any,
    business: str = "VoxDesk",
    call_id=None,
    promise_id=None,
    note: str = "",
    client=None,
    send_sms: Callable[[str, str], Awaitable[bool] | bool] | None = None,
) -> PaymentLinkResult:
    """Create the intent, text the link, and report exactly what happened."""
    amount = _money(amount_bdt)
    if not caller_number:
        return PaymentLinkResult(
            ok=False,
            status="no_payer_number",
            message=(
                "I don't have a number to send that to. Let me take it and have "
                "the link sent."
            ),
            amount_bdt=amount,
        )

    try:
        intent = await trust_payments.create_intent(
            session,
            tenant_id=tenant_id,
            amount_bdt=amount,
            call_id=call_id,
            promise_id=promise_id,
            payer_msisdn=caller_number,
            client=client,
        )
    except trust_payments.PaymentNotConfigured:
        return PaymentLinkResult(
            ok=False,
            status="not_configured",
            message=(
                "I can't take a payment on this call. I'll have someone from the "
                "team send you the details."
            ),
            amount_bdt=amount,
        )
    except trust_payments.PaymentProviderError:
        return PaymentLinkResult(
            ok=False,
            status="provider_error",
            message=(
                "The payment page isn't responding right now. Let me take your "
                "number and send it shortly."
            ),
            amount_bdt=amount,
        )
    except ValueError as exc:
        return PaymentLinkResult(
            ok=False, status="rejected", message=str(exc), amount_bdt=amount
        )

    sent = await trust_payments.send_link(intent, send_sms=send_sms)
    if not sent:
        # The intent exists and can be re-sent from the dashboard; the caller is
        # told the truth rather than "check your messages" for a message that
        # never left.
        return PaymentLinkResult(
            ok=False,
            status="sms_failed",
            message=(
                "I couldn't get the text out. I can read the link to you, or send "
                "it again in a moment."
            ),
            intent_id=str(intent.id),
            checkout_url=intent.checkout_url or "",
            amount_bdt=amount,
        )

    await session.commit()
    reference = f" for {note}" if note.strip() else ""
    return PaymentLinkResult(
        ok=True,
        status="link_sent",
        message=(
            f"I've texted you a bKash link for ৳{amount:,.2f}{reference}. "
            "Pay on the bKash page yourself — we never ask for your PIN or OTP. "
            "The payment isn't complete until bKash confirms it."
        ),
        intent_id=str(intent.id),
        checkout_url=intent.checkout_url or "",
        amount_bdt=amount,
    )


__all__ = [
    "SEND_PAYMENT_LINK_TOOL_SCHEMA",
    "PaymentLinkResult",
    "create_and_send_payment_link",
]
