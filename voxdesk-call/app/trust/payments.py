# File: app/trust/payments.py — bKash payment link, verified callback (P5)
"""Take a payment by SMS link, and never call anything "paid" that is not.

The flow
--------
1. ``create_intent`` mints a tenant-unique ``merchantInvoiceNumber`` and calls
   bKash's Tokenized Checkout **create** endpoint from the server. bKash returns
   ``paymentID`` plus a ``bkashURL`` the caller opens themselves.
2. ``send_link`` texts that URL. The message states the amount and is checked by
   ``assert_no_pin_request`` before it is sent: we never ask for a PIN, an OTP or
   a card number, in any language, over any channel.
3. The caller pays on bKash's hosted page. bKash then hits our callback.
4. ``handle_callback`` **does not trust the callback**. The redirect's
   ``status=success`` is advisory -- a caller can type it by hand. The intent
   becomes ``paid`` only after the provider's own query/execute response says
   ``Completed`` with a transaction id and a matching amount. Repeat callbacks
   are idempotent: the same ``trxID`` never double-books and never re-audits.

Endpoints (bKash Tokenized Checkout v1.2.0-beta, from bKash's developer docs):
``POST {base}/tokenized/checkout/token/grant``, ``POST {base}/tokenized/checkout/create``,
``POST {base}/tokenized/checkout/execute``, ``GET {base}/tokenized/checkout/payment/query/{paymentID}``.
Sandbox base: ``https://tokenized.sandbox.bka.sh/v1.2.0-beta``; live base:
``https://tokenized.pay.bka.sh/v1.2.0-beta``. Both are validated as outbound URLs
before any request, so a misconfigured base cannot be pointed at the metadata
service.

Credentials come from the environment only. Missing credentials raise
``PaymentNotConfigured`` -- the call does not silently pretend a link was sent.
"""

from __future__ import annotations

import asyncio
import os
import re
import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any, Callable

import httpx
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.ssrf import OutboundUrlError, validate_outbound_url
from app.db.models import AuditAction
from app.db.trust_models import CallPromise, PaymentIntent
from app.trust.promises import utcnow

SANDBOX_BASE = "https://tokenized.sandbox.bka.sh/v1.2.0-beta"
LIVE_BASE = "https://tokenized.pay.bka.sh/v1.2.0-beta"

REQUEST_TIMEOUT = 10.0
MAX_ATTEMPTS = 3
LINK_TTL = timedelta(hours=24)

#: Amounts are compared in poisha (integer) so 100.00 never equals 99.999999.
def _poisha(amount: Any) -> int:
    return int(round(float(str(amount).replace(",", "")) * 100))


class PaymentNotConfigured(RuntimeError):
    """bKash credentials are not present. The caller must fix configuration."""

    def __init__(self, message: str, missing: tuple[str, ...] = ()) -> None:
        super().__init__(message)
        self.missing = missing


class PaymentProviderError(RuntimeError):
    """The provider answered, and the answer was a refusal."""

    def __init__(self, message: str, *, status_code: int = 0, code: str = "") -> None:
        super().__init__(message)
        self.status_code = status_code
        self.code = code


#: The phrase set that would make a message a credential request. Kept next to
#: the sender so it cannot drift from the truth gate's rule.
_PIN_REQUEST = re.compile(
    r"(?:give|provide|tell|share|send|reply with)\s+(?:us\s+)?(?:your\s+)?"
    r"(?:pin|otp|one[- ]time password|verification code|card number)"
    r"|(?:পিন|ওটিপি|পিন\s*নম্বর)[^.।]{0,40}?(?:বলুন|দিন|পাঠান|জানান|শেয়ার\s*করুন)",
    re.IGNORECASE,
)


def assert_no_pin_request(message: str) -> None:
    """Raise if a message asks the caller for a credential.

    This runs on every outbound payment message *and* on every sentence the
    truth gate sees, so "never collect a PIN" is one rule enforced in two places
    rather than a promise in a document.
    """
    if _PIN_REQUEST.search(message or ""):
        raise ValueError("refusing to send or speak a PIN/OTP request")


def assert_not_voice_collected(*sentences: str) -> None:
    """P5's voice rule: a payment may never be driven by spoken credentials."""
    for sentence in sentences:
        assert_no_pin_request(sentence)


@dataclass(slots=True)
class BkashCredentials:
    base_url: str
    app_key: str
    app_secret: str
    username: str
    password: str
    callback_url: str
    sandbox: bool = True

    @classmethod
    def from_env(cls) -> "BkashCredentials":
        missing: list[str] = []
        values: dict[str, str] = {}
        for env, field in (
            ("BKASH_BASE_URL", "base_url"),
            ("BKASH_APP_KEY", "app_key"),
            ("BKASH_APP_SECRET", "app_secret"),
            ("BKASH_USERNAME", "username"),
            ("BKASH_PASSWORD", "password"),
            ("BKASH_CALLBACK_URL", "callback_url"),
        ):
            value = (os.getenv(env) or "").strip()
            if not value:
                missing.append(env)
            values[field] = value
        if missing:
            raise PaymentNotConfigured(
                "bKash credentials are not configured; set "
                + ", ".join(missing)
                + " before sending a payment link",
                missing=tuple(missing),
            )
        base_url = values["base_url"].rstrip("/")
        try:
            validate_outbound_url(base_url, require_https=True)
        except OutboundUrlError as exc:
            raise PaymentNotConfigured(f"BKASH_BASE_URL rejected: {exc}") from exc
        return cls(
            base_url=base_url,
            app_key=values["app_key"],
            app_secret=values["app_secret"],
            username=values["username"],
            password=values["password"],
            callback_url=values["callback_url"],
            sandbox="sandbox" in base_url,
        )


@dataclass(slots=True)
class CreatedPayment:
    payment_id: str
    checkout_url: str
    raw: dict[str, Any]


@dataclass(slots=True)
class ProviderVerdict:
    """What bKash says about a payment. The only source of ``paid``."""

    completed: bool
    trx_id: str = ""
    amount: float = 0.0
    status: str = ""
    raw: dict[str, Any] | None = None


class BkashClient:
    """Thin, injectable client: the tests pass a fake transport, not a monkeypatch."""

    def __init__(
        self,
        credentials: BkashCredentials,
        *,
        transport: httpx.AsyncBaseTransport | None = None,
        sleep: Callable[[float], Any] = asyncio.sleep,
    ) -> None:
        self.credentials = credentials
        self._transport = transport
        self._sleep = sleep
        self._token: str | None = None
        self._token_expires_at: datetime | None = None

    # -- plumbing -------------------------------------------------------- #
    def _client(self) -> httpx.AsyncClient:
        return httpx.AsyncClient(
            timeout=REQUEST_TIMEOUT, follow_redirects=False, transport=self._transport
        )

    async def _post(self, path: str, *, json_body: dict[str, Any], headers: dict[str, str]) -> dict[str, Any]:
        url = f"{self.credentials.base_url}{path}"
        validate_outbound_url(url, require_https=True)
        last: Exception | None = None
        for attempt in range(MAX_ATTEMPTS):
            try:
                async with self._client() as client:
                    response = await client.post(url, json=json_body, headers=headers)
                if response.status_code >= 500 or response.status_code == 429:
                    raise PaymentProviderError(
                        f"bKash transient failure ({response.status_code})",
                        status_code=response.status_code,
                    )
                payload = response.json() if response.content else {}
                if response.status_code >= 400:
                    raise PaymentProviderError(
                        f"bKash refused the request ({response.status_code})",
                        status_code=response.status_code,
                        code=str(payload.get("errorCode") or ""),
                    )
                return payload
            except (httpx.TransportError, PaymentProviderError) as exc:
                last = exc
                transient = isinstance(exc, httpx.TransportError) or getattr(
                    exc, "status_code", 0
                ) in (429, 500, 502, 503, 504)
                if not transient or attempt == MAX_ATTEMPTS - 1:
                    raise
                await self._sleep(0.2 * (2**attempt))
        raise PaymentProviderError(f"bKash request failed: {last}")

    async def _get(self, path: str, *, headers: dict[str, str]) -> dict[str, Any]:
        url = f"{self.credentials.base_url}{path}"
        validate_outbound_url(url, require_https=True)
        async with self._client() as client:
            response = await client.get(url, headers=headers)
        if response.status_code >= 400:
            raise PaymentProviderError(
                f"bKash refused the query ({response.status_code})",
                status_code=response.status_code,
            )
        return response.json() if response.content else {}

    # -- auth ------------------------------------------------------------ #
    async def grant_token(self, *, now: datetime | None = None) -> str:
        moment = now or utcnow()
        if self._token and self._token_expires_at and self._token_expires_at > moment:
            return self._token
        payload = await self._post(
            "/tokenized/checkout/token/grant",
            json_body={
                "app_key": self.credentials.app_key,
                "app_secret": self.credentials.app_secret,
            },
            headers={
                "Content-Type": "application/json",
                "Accept": "application/json",
                "username": self.credentials.username,
                "password": self.credentials.password,
            },
        )
        token = str(payload.get("id_token") or "")
        if not token:
            raise PaymentProviderError("bKash returned no id_token", code="no_id_token")
        expires_in = int(payload.get("expires_in") or 3600)
        # 60s of slack: network latency and clock skew otherwise expire the token
        # mid-flight, which surfaces as an unhelpful 401 on create.
        self._token = token
        self._token_expires_at = moment + timedelta(seconds=max(60, expires_in - 60))
        return token

    async def _auth_headers(self) -> dict[str, str]:
        token = await self.grant_token()
        return {
            "Content-Type": "application/json",
            "Accept": "application/json",
            "authorization": token,
            "x-app-key": self.credentials.app_key,
        }

    # -- operations ------------------------------------------------------ #
    async def create_payment(
        self, *, amount_bdt: Any, invoice_number: str, payer_reference: str
    ) -> CreatedPayment:
        payload = await self._post(
            "/tokenized/checkout/create",
            json_body={
                "mode": "0011",
                "payerReference": payer_reference[:255] or invoice_number,
                "callbackURL": self.credentials.callback_url,
                # bKash's parser is picky: a string with two decimals, never a float.
                "amount": f"{float(str(amount_bdt)):.2f}",
                "currency": "BDT",
                "intent": "sale",
                "merchantInvoiceNumber": invoice_number,
            },
            headers=await self._auth_headers(),
        )
        payment_id = str(payload.get("paymentID") or "")
        checkout_url = str(payload.get("bkashURL") or "")
        if not payment_id or not checkout_url:
            raise PaymentProviderError(
                "bKash create returned no paymentID/bkashURL", code="incomplete_create"
            )
        validate_outbound_url(checkout_url, require_https=True)
        return CreatedPayment(payment_id=payment_id, checkout_url=checkout_url, raw=payload)

    async def execute_payment(self, payment_id: str) -> dict[str, Any]:
        return await self._post(
            "/tokenized/checkout/execute",
            json_body={"paymentID": payment_id},
            headers=await self._auth_headers(),
        )

    async def query_payment(self, payment_id: str) -> dict[str, Any]:
        return await self._get(
            f"/tokenized/checkout/payment/query/{payment_id}",
            headers=await self._auth_headers(),
        )

    async def verify(self, payment_id: str) -> ProviderVerdict:
        """Ask the provider, not the browser, whether the money arrived."""
        raw = await self.query_payment(payment_id)
        status = str(raw.get("transactionStatus") or raw.get("status") or "")
        if status not in ("Completed", "completed"):
            return ProviderVerdict(completed=False, status=status, raw=raw)
        return ProviderVerdict(
            completed=True,
            trx_id=str(raw.get("trxID") or ""),
            amount=float(raw.get("amount") or 0.0),
            status=status,
            raw=raw,
        )


def _default_client() -> BkashClient:
    return BkashClient(BkashCredentials.from_env())


def _provider_state(raw: dict[str, Any] | None) -> dict[str, Any]:
    """Trim a provider payload to the fields we are willing to persist."""
    if not raw:
        return {}
    keep = (
        "paymentID",
        "trxID",
        "transactionStatus",
        "amount",
        "currency",
        "merchantInvoiceNumber",
        "statusCode",
        "statusMessage",
    )
    return {key: raw[key] for key in keep if key in raw}


# --------------------------------------------------------------------------- #
# intent lifecycle
# --------------------------------------------------------------------------- #

async def create_intent(
    session: AsyncSession,
    *,
    tenant_id: uuid.UUID,
    amount_bdt: Any,
    call_id: uuid.UUID | None = None,
    promise_id: uuid.UUID | None = None,
    payer_msisdn: str = "",
    client: BkashClient | None = None,
    now: datetime | None = None,
) -> PaymentIntent:
    """Create the provider payment and persist the intent.

    ``idempotency_key`` is derived from tenant + amount + call + promise: asking
    twice for the same thing returns the existing intent instead of charging the
    caller twice.
    """
    if _poisha(amount_bdt) <= 0:
        raise ValueError("payment amount must be greater than zero")

    idempotency_key = "bkash:" + ":".join(
        [
            str(tenant_id),
            str(call_id or "-"),
            str(promise_id or "-"),
            f"{_poisha(amount_bdt)}",
        ]
    )
    existing = (
        await session.scalars(
            select(PaymentIntent).where(
                PaymentIntent.tenant_id == tenant_id,
                PaymentIntent.idempotency_key == idempotency_key,
            )
        )
    ).first()
    if existing is not None and existing.status in ("created", "link_sent", "paid"):
        return existing

    invoice_number = f"VD-{uuid.uuid4().hex[:16].upper()}"
    provider = client or _default_client()
    created = await provider.create_payment(
        amount_bdt=amount_bdt,
        invoice_number=invoice_number,
        payer_reference=str(call_id or invoice_number),
    )

    moment = now or utcnow()
    row = existing or PaymentIntent(
        tenant_id=tenant_id,
        idempotency_key=idempotency_key,
        invoice_number=invoice_number,
    )
    row.call_id = call_id
    row.promise_id = promise_id
    row.provider = "bkash"
    row.amount_bdt = float(f"{float(str(amount_bdt)):.2f}")
    row.currency = "BDT"
    row.invoice_number = invoice_number
    row.status = "created"
    row.provider_payment_id = created.payment_id
    row.checkout_url = created.checkout_url
    row.payer_msisdn = payer_msisdn
    row.expires_at = moment + LINK_TTL
    row.last_verified_at = None
    row.provider_state = _provider_state(created.raw)
    session.add(row)
    await session.flush()

    from app.auth.service import record_audit

    await record_audit(
        session,
        action=AuditAction.PAYMENT_LINK_CREATED,
        tenant_id=tenant_id,
        actor_type="system",
        resource_type="payment_intent",
        resource_id=row.id,
        detail={
            "amount_bdt": str(row.amount_bdt),
            "invoice": row.invoice_number,
            "provider_payment_id": row.provider_payment_id,
        },
        commit=False,
    )
    await session.flush()
    return row


def build_link_message(*, amount_bdt: Any, checkout_url: str, business: str = "VoxDesk") -> str:
    """The SMS body. Checked for credential requests before it is returned."""
    message = (
        f"{business}: pay ৳{float(str(amount_bdt)):.2f} with bKash here: {checkout_url} "
        "Pay on the bKash page yourself. We never ask for your PIN or OTP."
    )
    assert_no_pin_request(message)
    return message


async def send_link(
    intent: PaymentIntent, *, send_sms: Callable[[str, str], Any] | None = None
) -> bool:
    """Text the link. Returns whether the provider accepted the SMS."""
    if not intent.payer_msisdn:
        raise ValueError("no payer number to send the payment link to")
    if not intent.checkout_url:
        raise ValueError("this intent has no checkout URL")
    message = build_link_message(amount_bdt=intent.amount_bdt, checkout_url=intent.checkout_url)
    if send_sms is None:
        from app.integrations.notifications import send_sms as _send_sms

        send_sms = _send_sms
    sent = await send_sms(intent.payer_msisdn, message)
    if sent:
        intent.status = "link_sent"
    return bool(sent)


@dataclass(slots=True)
class CallbackOutcome:
    """What the webhook tells the caller of the endpoint."""

    accepted: bool
    status: str
    reason: str = ""
    intent_id: uuid.UUID | None = None
    already_paid: bool = False


async def handle_callback(
    session: AsyncSession,
    *,
    payment_id: str,
    client: BkashClient | None = None,
    now: datetime | None = None,
) -> CallbackOutcome:
    """Verify a callback against the provider, then (maybe) mark it paid.

    Deleting the ``Query`` is the classic bug: the browser's
    ``?status=success`` is not evidence. Every callback costs one provider query,
    and ``paid`` is written only from its answer.
    """
    if not payment_id:
        return CallbackOutcome(accepted=False, status="invalid", reason="missing paymentID")

    row = (
        await session.scalars(
            select(PaymentIntent).where(PaymentIntent.provider_payment_id == payment_id)
        )
    ).first()
    if row is None:
        return CallbackOutcome(accepted=False, status="unknown_payment")

    if row.status == "paid":
        return CallbackOutcome(
            accepted=True, status="paid", reason="already verified", intent_id=row.id, already_paid=True
        )

    provider = client or _default_client()
    verdict = await provider.verify(payment_id)

    moment = now or utcnow()
    row.last_verified_at = moment
    row.provider_state = _provider_state(verdict.raw)

    from app.auth.service import record_audit

    if not verdict.completed or not verdict.trx_id:
        if verdict.status in ("Canceled", "canceled", "Expired", "expired", "Failed", "failed"):
            row.status = "failed"
        await record_audit(
            session,
            action=AuditAction.PAYMENT_VERIFICATION_FAILED,
            tenant_id=row.tenant_id,
            actor_type="system",
            resource_type="payment_intent",
            resource_id=row.id,
            detail={"provider_status": verdict.status, "provider_payment_id": payment_id},
            commit=False,
        )
        await session.flush()
        return CallbackOutcome(
            accepted=False,
            status=row.status,
            reason=f"provider reports {verdict.status or 'no completion'}",
            intent_id=row.id,
        )

    if _poisha(verdict.amount) != _poisha(row.amount_bdt):
        # A "Completed" payment for the wrong amount is a finding, not a success.
        await record_audit(
            session,
            action=AuditAction.PAYMENT_VERIFICATION_FAILED,
            tenant_id=row.tenant_id,
            actor_type="system",
            resource_type="payment_intent",
            resource_id=row.id,
            detail={
                "reason": "amount_mismatch",
                "expected": str(row.amount_bdt),
                "provider": f"{verdict.amount:.2f}",
            },
            commit=False,
        )
        await session.flush()
        return CallbackOutcome(
            accepted=False, status="amount_mismatch", reason="amount mismatch", intent_id=row.id
        )

    row.status = "paid"
    row.provider_trx_id = verdict.trx_id
    row.paid_at = moment
    if row.promise_id is not None:
        promise = (
            await session.scalars(
                select(CallPromise).where(
                    CallPromise.id == row.promise_id,
                    CallPromise.tenant_id == row.tenant_id,
                )
            )
        ).first()
        if promise is not None and promise.status == "pending":
            # The refund/quote promise this payment settles is now kept -- by the
            # provider's confirmation, not by our hope.
            promise.status = "kept"
            promise.resolved_at = moment
            promise.resolution_note = f"settled by bKash payment {verdict.trx_id}"

    await record_audit(
        session,
        action=AuditAction.PAYMENT_CONFIRMED,
        tenant_id=row.tenant_id,
        actor_type="system",
        resource_type="payment_intent",
        resource_id=row.id,
        detail={
            "trx_id": verdict.trx_id,
            "amount_bdt": str(row.amount_bdt),
            "provider_status": verdict.status,
        },
        commit=False,
    )
    await session.flush()
    return CallbackOutcome(accepted=True, status="paid", intent_id=row.id)


__all__ = [
    "BkashClient",
    "BkashCredentials",
    "CallbackOutcome",
    "CreatedPayment",
    "LINK_TTL",
    "LIVE_BASE",
    "MAX_ATTEMPTS",
    "PaymentNotConfigured",
    "PaymentProviderError",
    "ProviderVerdict",
    "REQUEST_TIMEOUT",
    "SANDBOX_BASE",
    "assert_no_pin_request",
    "assert_not_voice_collected",
    "build_link_message",
    "create_intent",
    "handle_callback",
    "send_link",
]
