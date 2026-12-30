# File: app/billing/providers/bkash.py — F13: bKash Tokenized Checkout
"""bKash (Bangladesh) as a payment rail for **the tenant's** money.

What bKash's Tokenized Checkout is, in the three calls that matter
------------------------------------------------------------------
1. ``POST /tokenized/checkout/token/grant`` — exchange ``app_key``/``app_secret``
   plus a merchant username/password for a short-lived ``id_token``.
2. ``POST /tokenized/checkout/create`` — create a payment for an amount; the
   response carries ``paymentID`` and ``bkashURL``. That URL is the payment link
   F12 texts to the caller.
3. ``POST /tokenized/checkout/payment/status`` — ask what happened to a payment.
   Nothing here treats a URL, a redirect or a callback as proof of payment; only
   this query (or a server-side reconciliation) can say that.

Two bKash-specific facts that shape the code
--------------------------------------------
* **HTTP 200 does not mean success.** Every business failure also returns 200,
  with ``statusCode`` ≠ ``"0000"``. `_raise_for_business_error` is therefore called
  on every response body, and a 200 with a bad code is a typed error — not a link.
* **The amount is a decimal string, and BDT is the only currency.** Minor units are
  converted once (`money_to_string`) and a non-BDT currency is refused before any
  request: silently sending ``USD`` to a BDT-only rail is how a caller ends up
  charged a hundred times the intended amount.

What this adapter deliberately does not do
------------------------------------------
It does not claim a payment was made. ``capabilities`` contains exactly
``PAYMENT_LINK`` and ``HEALTH_CHECK``: no subscription operations (bKash has none
for us), no invoice objects (we do not pretend its payment status is one), and no
webhook verification (bKash's callback is a browser redirect with query
parameters — trusting it would be trusting the payer's browser).
"""

from __future__ import annotations

import re
import time
from typing import Any

from app.billing.base import (
    BillingCapability,
    BillingContextConfig,
    BillingProvider,
    HealthResult,
    RemotePaymentLink,
)
from app.billing.errors import (
    BillingAuthError,
    BillingConfigurationError,
    BillingPermanentError,
    BillingRateLimited,
    BillingValidationError,
)

#: Sandbox and live bases. Overridable through the `base_url` setting, because a
#: merchant whose account lives on a different cluster gets a different host.
SANDBOX_BASE = "https://tokenized.sandbox.bka.sh/v1.2.0-beta"
LIVE_BASE = "https://tokenized.pay.bka.sh/v1.2.0-beta"

#: The only currency this rail settles in.
SUPPORTED_CURRENCY = "BDT"

#: bKash's "everything worked" code.
SUCCESS_CODE = "0000"

#: Codes that mean "your credentials or token are wrong", not "try again".
AUTH_CODES = frozenset({"2001", "2002", "2024", "2025", "2028", "2029", "2051", "2052"})
#: Codes that mean "slow down".
RATE_CODES = frozenset({"2053", "2054", "4290"})

#: Anything that would put a bKash-invalid character in an invoice number.
_INVOICE_SAFE = re.compile(r"[^A-Za-z0-9_-]")

#: Refresh the token this many seconds before it expires, so a request never races
#: the expiry it is using.
TOKEN_SKEW_SECONDS = 30


def money_to_string(amount_minor: int, currency: str = SUPPORTED_CURRENCY) -> str:
    """`2500` BDT → ``"25.00"``. bKash wants a decimal string, never a float."""
    _require_bdt(currency)
    if amount_minor <= 0:
        raise BillingValidationError("a payment needs a positive amount", provider="bkash")
    whole, minor = divmod(int(amount_minor), 100)
    return f"{whole}.{minor:02d}"


def _require_bdt(currency: str) -> None:
    code = (currency or "").strip().upper()
    if code != SUPPORTED_CURRENCY:
        raise BillingValidationError(
            f"bKash settles in {SUPPORTED_CURRENCY} only, got {currency!r}",
            provider="bkash",
        )


def invoice_number(idempotency_key: str, *, fallback: str = "") -> str:
    """A stable, bKash-legal invoice number derived from our idempotency key.

    bKash has no ``Idempotency-Key`` header, so this is the closest thing to one: the
    same key produces the same ``merchantInvoiceNumber``. It is **not** a guarantee —
    bKash may still create a second payment for a retry — which is why the caller in
    F12 keeps its own per-(call, option) record and why this limitation is written
    down instead of assumed away.
    """
    raw = (idempotency_key or fallback or "").strip()
    cleaned = _INVOICE_SAFE.sub("-", raw)[:30].strip("-")
    if not cleaned:
        raise BillingValidationError(
            "bKash needs a merchant invoice number and none could be derived",
            provider="bkash",
        )
    return cleaned


class BkashProvider(BillingProvider):
    """Tokenized Checkout, with the token cached for the life of the instance."""

    name = "bkash"
    capabilities = frozenset(
        {BillingCapability.PAYMENT_LINK, BillingCapability.HEALTH_CHECK}
    )

    def __init__(self, config: BillingContextConfig) -> None:
        super().__init__(config)
        self._token: str = ""
        self._token_expires_at: float = 0.0

    # ------------------------------------------------------------- plumbing ---

    def _base(self) -> str:
        configured = (self.config.base_url or "").strip().rstrip("/")
        return configured or SANDBOX_BASE

    def _credentials(self) -> tuple[str, str, str, str]:
        return self.config.require("app_key", "app_secret", "username", "password")

    async def _access_token(self) -> str:
        """Grant (or reuse) the id_token.

        Cached per adapter instance and refreshed `TOKEN_SKEW_SECONDS` early. An
        adapter is built per operation (`registry.build` deliberately never caches
        one), so in practice this saves the second grant inside a single operation —
        it is not a process-wide token cache, and saying so is cheaper than pretending
        otherwise.
        """
        if self._token and time.monotonic() < self._token_expires_at:
            return self._token
        app_key, app_secret, username, password = self._credentials()
        _, data = await self.request(
            "POST",
            f"{self._base()}/tokenized/checkout/token/grant",
            form=None,
            headers={
                "username": username,
                "password": password,
                "Content-Type": "application/json",
                "Accept": "application/json",
            },
            # The body is JSON, not form encoding: `request()` only carries forms, so
            # the JSON payload goes through httpx via `json_body`.
            json_body={"app_key": app_key, "app_secret": app_secret},
        )
        _raise_for_business_error(data)
        token = str((data or {}).get("id_token") or "").strip() if isinstance(data, dict) else ""
        if not token:
            raise BillingAuthError(
                "bKash returned no id_token", provider=self.name
            )
        expires_in = _int((data or {}).get("expires_in"), default=3600)
        self._token = token
        self._token_expires_at = time.monotonic() + max(0, expires_in - TOKEN_SKEW_SECONDS)
        return token

    def _auth_headers(self, token: str) -> dict[str, str]:
        app_key, _, _, _ = self._credentials()
        return {
            "Authorization": token,
            "X-App-Key": app_key,
            "Content-Type": "application/json",
            "Accept": "application/json",
        }

    async def _post(self, path: str, body: dict[str, Any]) -> dict[str, Any]:
        token = await self._access_token()
        _, data = await self.request(
            "POST", f"{self._base()}{path}", headers=self._auth_headers(token),
            json_body=body,
        )
        if isinstance(data, dict) and str(data.get("statusCode")) in AUTH_CODES:
            # The token was rejected. Drop it so a retry inside this operation
            # grants a fresh one instead of replaying a dead credential.
            self._token = ""
            self._token_expires_at = 0.0
        _raise_for_business_error(data)
        return data if isinstance(data, dict) else {}

    # ---------------------------------------------------------------- money ---

    async def create_payment_link(
        self, *, amount_minor: int, currency: str, description: str,
        tenant_id: str, metadata: dict[str, str] | None = None,
        idempotency_key: str = "",
    ) -> RemotePaymentLink:
        """Create a bKash payment and return its `bkashURL` as the link.

        ``callbackURL`` is where bKash sends the payer's browser afterwards. It is
        required by the API, so a missing one is a configuration error rather than a
        quietly invented URL.
        """
        _require_bdt(currency)
        amount = money_to_string(int(amount_minor), currency)
        callback = (self.config.success_url or "").strip()
        if not callback:
            raise BillingConfigurationError(
                "bKash requires a callback URL; set BILLING_CHECKOUT_SUCCESS_URL",
                provider=self.name,
            )
        invoice = invoice_number(
            idempotency_key, fallback=str((metadata or {}).get("voxdesk_option", ""))
        )
        body = {
            "mode": "0011",
            "payerReference": invoice,
            "callbackURL": callback,
            "amount": amount,
            "currency": SUPPORTED_CURRENCY,
            "intent": "sale",
            "merchantInvoiceNumber": invoice,
        }
        data = await self._post("/tokenized/checkout/create", body)
        payment_id = str(data.get("paymentID") or "").strip()
        url = str(data.get("bkashURL") or "").strip()
        if not payment_id or not url:
            # A 0000 with no URL is not a success we can act on. Refuse loudly.
            raise BillingPermanentError(
                "bKash returned no paymentID/bkashURL", provider=self.name
            )
        return RemotePaymentLink(
            external_id=payment_id,
            url=url,
            amount_minor=int(amount_minor),
            currency=SUPPORTED_CURRENCY,
        )

    async def query_payment(self, payment_id: str) -> dict[str, Any]:
        """What bKash says about one payment. Never a claim of payment by itself.

        Returned as a normalised dict rather than an `RemoteInvoice`: an invoice in
        this codebase means *we* bill the tenant, and a caller's payment must not be
        mistaken for one.
        """
        if not (payment_id or "").strip():
            raise BillingValidationError("payment_id is required", provider=self.name)
        data = await self._post(
            "/tokenized/checkout/payment/status", {"paymentID": payment_id.strip()}
        )
        return {
            "payment_id": str(data.get("paymentID") or payment_id),
            "transaction_status": str(data.get("transactionStatus") or ""),
            "trx_id": str(data.get("trxID") or ""),
            "amount": str(data.get("amount") or ""),
            "currency": str(data.get("currency") or SUPPORTED_CURRENCY),
            "status_code": str(data.get("statusCode") or ""),
        }

    async def health_check(self) -> HealthResult:
        async def probe() -> None:
            await self._access_token()

        return await self._timed_health_check(probe)


def _int(value: Any, *, default: int) -> int:
    try:
        return int(str(value).strip())
    except (TypeError, ValueError):
        return default


def _raise_for_business_error(data: Any) -> None:
    """Turn bKash's 200-with-a-code convention into typed errors.

    Ambiguity is resolved towards failure: a body with no `statusCode` at all is not
    treated as success, because the one thing worse than a failed payment is a link
    that quietly points nowhere.
    """
    if not isinstance(data, dict):
        raise BillingPermanentError("bKash returned a non-object body", provider="bkash")
    code = str(data.get("statusCode", "")).strip()
    if code == SUCCESS_CODE:
        return
    message = str(data.get("statusMessage") or "bKash rejected the request")[:200]
    if code in AUTH_CODES:
        raise BillingAuthError(message, provider="bkash")
    if code in RATE_CODES:
        raise BillingRateLimited(message, provider="bkash")
    raise BillingPermanentError(
        f"bKash error {code or 'unknown'}: {message}", provider="bkash"
    )


__all__ = [
    "AUTH_CODES",
    "BkashProvider",
    "LIVE_BASE",
    "RATE_CODES",
    "SANDBOX_BASE",
    "SUCCESS_CODE",
    "SUPPORTED_CURRENCY",
    "TOKEN_SKEW_SECONDS",
    "invoice_number",
    "money_to_string",
]
