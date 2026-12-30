# File: app/billing/providers/nagad.py — F13: Nagad Payment Gateway
"""Nagad (Bangladesh) as a payment rail for **the tenant's** money.

Nagad's PGW is not a bearer-token API. Every request carries two things:

* a **signature** — RSA PKCS#1 v1.5 over SHA-256 of a *fixed-order* canonical string
  of the request's fields, base64-encoded, signed with the merchant's private key;
* **sensitive data** — the JSON payload AES-256-CBC encrypted under a fresh random
  key, with that key itself RSA-encrypted under Nagad's public key, and the two
  concatenated then base64-encoded.

Both halves are implemented here because getting either wrong produces a 400 from a
rail that gives no useful diagnostic, and because a canonical string built in the
wrong order looks exactly like a correct one until it is sent.

    **What is verified and what is not.** The cryptographic round trip *is* tested:
    the tests generate a 2048-bit key pair, encrypt, then decrypt with the private
    key and assert the recovered JSON is byte-identical to what was intended. What is
    **not** tested — because it cannot be, offline — is whether the canonical field
    order matches Nagad's server. That ordering comes from the public PGW
    documentation and the scheme is recorded in one place so a merchant who has the
    real spec can check it in a minute.

Two-step flow
-------------
1. ``POST /api/dfs/check-out/initialize/{merchantId}/{orderId}`` → ``paymentReferenceId``
2. ``POST /api/dfs/check-out/complete/{paymentReferenceId}`` → ``callBackUrl``

``callBackUrl`` is the payment link F12 texts. As with bKash, **nothing here treats a
redirect to that callback as proof of payment** — the callback is a URL Nagad hands to
the payer's browser, and only server-side verification (query/verify APIs, not in this
feature) may claim money arrived.
"""

from __future__ import annotations

import base64
import json
import os
import re
from typing import Any

from app.billing.base import (
    BillingCapability,
    BillingProvider,
    HealthResult,
    RemotePaymentLink,
)
from app.billing.errors import (
    BillingConfigurationError,
    BillingPermanentError,
    BillingValidationError,
)

#: PGW sandbox and production bases.
SANDBOX_BASE = "https://sandbox-ssl.mynagad.com:10060"
LIVE_BASE = "https://api.mynagad.com"

#: Nagad's ISO-4217 numeric code for BDT. Not "BDT": the field takes the code.
CURRENCY_CODE = "050"
SUPPORTED_CURRENCY = "BDT"

#: Canonical-string field order for each call — the whole reason this file exists.
INITIALIZE_FIELDS = ("merchantId", "orderId", "datetime", "challenge")
COMPLETE_FIELDS = (
    "merchantId",
    "orderId",
    "paymentRefId",
    "amount",
    "currencyCode",
    "intent",
    "merchantCallbackURL",
    "additionalMerchantInfo",
)

#: `orderId` is alphanumeric in Nagad's own examples; anything else is normalised.
_ORDER_SAFE = re.compile(r"[^A-Za-z0-9]")
#: A plausible Bangladeshi operator prefix. Nagad's initialize requires an `account`
#: field; the merchant never learns the payer's number in this flow, so the value is
#: a placeholder that is documented rather than passed off as real data.
_PLACEHOLDER_ACCOUNT = "01700000000"


def money_to_string(amount_minor: int) -> str:
    """`2500` BDT → ``"25.00"``. The complete call takes a decimal string."""
    if amount_minor <= 0:
        raise BillingValidationError("a payment needs a positive amount", provider="nagad")
    whole, minor = divmod(int(amount_minor), 100)
    return f"{whole}.{minor:02d}"


def require_bdt(currency: str) -> str:
    code = (currency or "").strip().upper()
    if code != SUPPORTED_CURRENCY:
        raise BillingValidationError(
            f"Nagad settles in {SUPPORTED_CURRENCY} only, got {currency!r}", provider="nagad"
        )
    return CURRENCY_CODE


def order_id(idempotency_key: str, *, fallback: str = "") -> str:
    """A stable alphanumeric order id derived from our idempotency key.

    Deterministic on purpose: the same key produces the same ``orderId``, so a retry
    is at least attributable. Nagad is not obliged to deduplicate it, and the caller
    (F12) keeps the authoritative per-(call, option) record.
    """
    raw = (idempotency_key or fallback or "").strip()
    cleaned = _ORDER_SAFE.sub("", raw)[:40]
    if not cleaned:
        raise BillingValidationError(
            "Nagad needs an order id and none could be derived", provider="nagad"
        )
    return cleaned


def canonical_string(fields: dict[str, Any], order: tuple[str, ...]) -> str:
    """``k=v&k=v`` in exactly the documented order.

    Missing fields become an empty value rather than being skipped: a dropped
    ``&key=`` changes the string, and Nagad would reject a signature that our own
    tests would still call consistent.
    """
    return "&".join(f"{name}={fields.get(name, '')}" for name in order)


def _b64(data: bytes) -> str:
    return base64.b64encode(data).decode("ascii")


class NagadCrypto:
    """The two primitives, in one place so the scheme can be audited at a glance.

    `cryptography` is imported lazily: this module is imported by the registry at
    start-up, and a deployment that never touches Nagad should not pay for the import
    (nor fail if the wheel is absent).
    """

    def __init__(self, *, merchant_private_key: str, nagad_public_key: str) -> None:
        try:
            from cryptography.hazmat.primitives import hashes, padding, serialization
            from cryptography.hazmat.primitives.asymmetric import padding as asym_padding
            from cryptography.hazmat.primitives.asymmetric import rsa
            from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
        except ImportError as exc:  # pragma: no cover - dependency is installed here
            raise BillingConfigurationError(
                "Nagad requires the 'cryptography' package", provider="nagad"
            ) from exc

        self._hashes = hashes
        self._padding = padding
        self._asym_padding = asym_padding
        self._rsa = rsa
        self._Cipher = Cipher
        self._algorithms = algorithms
        self._modes = modes
        self._serialization = serialization
        self._private = self._load_private(merchant_private_key)
        self._nagad_public = self._load_public(nagad_public_key)

    # -- key loading --------------------------------------------------------

    @staticmethod
    def _pem(raw: str) -> str:
        """A PEM from an environment variable arrives with literal ``\\n``."""
        return (raw or "").replace("\\n", "\n").strip()

    def _load_private(self, pem: str):
        data = self._pem(pem).encode("utf-8")
        loader = self._serialization.load_pem_private_key
        try:
            return loader(data, password=None)
        except (ValueError, TypeError) as exc:
            raise BillingConfigurationError(
                "the Nagad merchant private key is not a usable PEM private key",
                provider="nagad",
            ) from exc

    def _load_public(self, pem: str):
        data = self._pem(pem).encode("utf-8")
        loader = self._serialization.load_pem_public_key
        try:
            return loader(data)
        except (ValueError, TypeError) as exc:
            raise BillingConfigurationError(
                "the Nagad public key is not a usable PEM public key", provider="nagad"
            ) from exc

    # -- primitives ---------------------------------------------------------

    def sign(self, message: str) -> str:
        """RSA PKCS#1 v1.5 / SHA-256, base64 — what Nagad expects in `signature`."""
        signature = self._private.sign(
            message.encode("utf-8"),
            self._asym_padding.PKCS1v15(),
            self._hashes.SHA256(),
        )
        return _b64(signature)

    def verify(self, message: str, signature_b64: str) -> bool:
        """Verify one of Nagad's own signatures. Used by reconciliation code, not here."""
        try:
            self._nagad_public.verify(
                base64.b64decode(signature_b64),
                message.encode("utf-8"),
                self._asym_padding.PKCS1v15(),
                self._hashes.SHA256(),
            )
        except Exception:  # noqa: BLE001 - an invalid signature is a False, not a crash
            return False
        return True

    def encrypt_payload(self, payload: dict[str, Any]) -> str:
        """``base64( rsa(key) || aes(data) )`` — Nagad's `sensitiveData`.

        The AES key is 16 random bytes, used as both key and IV (Nagad's scheme, not a
        choice worth defending: the key is single-use per request and itself RSA
        encrypted, so IV reuse has nothing to leak across requests).
        """
        key = os.urandom(16)
        body = json.dumps(payload, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
        padder = self._padding.PKCS7(128).padder()
        padded = padder.update(body) + padder.finalize()
        encryptor = self._Cipher(
            self._algorithms.AES(key), self._modes.CBC(key)
        ).encryptor()
        ciphertext = encryptor.update(padded) + encryptor.finalize()
        wrapped_key = self._nagad_public.encrypt(key, self._asym_padding.PKCS1v15())
        return _b64(wrapped_key + ciphertext)

    def decrypt_payload(self, sensitive_data_b64: str, *, key_size_bytes: int = 256) -> dict:
        """Inverse of `encrypt_payload`. Only used to prove the round trip in tests.

        Kept in the shipped module rather than the test file because a merchant
        debugging a rejection needs exactly this function, and because a decryption
        that no longer matches is a symptom worth having a name for.
        """
        blob = base64.b64decode(sensitive_data_b64)
        wrapped, ciphertext = blob[:key_size_bytes], blob[key_size_bytes:]
        key = self._private.decrypt(wrapped, self._asym_padding.PKCS1v15())
        decryptor = self._Cipher(
            self._algorithms.AES(key), self._modes.CBC(key)
        ).decryptor()
        padded = decryptor.update(ciphertext) + decryptor.finalize()
        unpadder = self._padding.PKCS7(128).unpadder()
        body = unpadder.update(padded) + unpadder.finalize()
        return json.loads(body.decode("utf-8"))


class NagadProvider(BillingProvider):
    """Initialize → complete, with both halves of Nagad's signing scheme."""

    name = "nagad"
    capabilities = frozenset(
        {BillingCapability.PAYMENT_LINK, BillingCapability.HEALTH_CHECK}
    )

    def _base(self) -> str:
        configured = (self.config.base_url or "").strip().rstrip("/")
        return configured or SANDBOX_BASE

    def _settings(self) -> tuple[str, str, str]:
        merchant_id, private_key, nagad_key = self.config.require(
            "merchant_id", "merchant_private_key", "nagad_public_key"
        )
        return merchant_id, private_key, nagad_key

    def crypto(self) -> NagadCrypto:
        _, private_key, nagad_key = self._settings()
        return NagadCrypto(merchant_private_key=private_key, nagad_public_key=nagad_key)

    def _client_ip(self) -> str:
        return str(self.config.extra.get("client_ip", "") or "").strip() or "127.0.0.1"

    def _headers(self) -> dict[str, str]:
        return {
            "Content-Type": "application/json",
            "X-KM-Api-Version": "0.2.0",
            "X-KM-IP-V4": self._client_ip(),
            "X-KM-Client-Type": "PC_WEB",
        }

    async def create_payment_link(
        self, *, amount_minor: int, currency: str, description: str,
        tenant_id: str, metadata: dict[str, str] | None = None,
        idempotency_key: str = "",
    ) -> RemotePaymentLink:
        """Two calls, one link. Returns Nagad's `callBackUrl`, never a template of it."""
        currency_code = require_bdt(currency)
        amount = money_to_string(int(amount_minor))
        merchant_id, _, _ = self._settings()
        callback = (self.config.success_url or "").strip()
        if not callback:
            raise BillingConfigurationError(
                "Nagad requires a merchant callback URL; set BILLING_CHECKOUT_SUCCESS_URL",
                provider=self.name,
            )
        crypto = self.crypto()
        order = order_id(
            idempotency_key, fallback=str((metadata or {}).get("voxdesk_option", ""))
        )
        issued_at = _timestamp()

        # ---- 1. initialize --------------------------------------------------
        init_fields = {
            "merchantId": merchant_id,
            "orderId": order,
            "datetime": issued_at,
            "challenge": order,
        }
        init_body = {
            "account": crypto.encrypt_payload({"account": _PLACEHOLDER_ACCOUNT}),
            "signature": crypto.sign(canonical_string(init_fields, INITIALIZE_FIELDS)),
        }
        _, init_data = await self.request(
            "POST",
            f"{self._base()}/api/dfs/check-out/initialize/{merchant_id}/{order}",
            headers=self._headers(),
            json_body=init_body,
        )
        reference = _string_field(init_data, "paymentReferenceId")
        if not reference:
            raise BillingPermanentError(
                "Nagad initialize returned no paymentReferenceId", provider=self.name
            )

        # ---- 2. complete ----------------------------------------------------
        extra_info = {
            "voxdesk_tenant_id": str(tenant_id),
            "voxdesk_call_id": str((metadata or {}).get("voxdesk_call_id", "")),
            "voxdesk_option": str((metadata or {}).get("voxdesk_option", "")),
            "description": description[:200],
        }
        complete_fields = {
            "merchantId": merchant_id,
            "orderId": order,
            "paymentRefId": reference,
            "amount": amount,
            "currencyCode": currency_code,
            "intent": "sale",
            "merchantCallbackURL": callback,
            "additionalMerchantInfo": "null",
        }
        complete_body = {
            "sensitiveData": crypto.encrypt_payload(extra_info),
            "signature": crypto.sign(canonical_string(complete_fields, COMPLETE_FIELDS)),
            "merchantCallbackURL": callback,
        }
        _, done = await self.request(
            "POST",
            f"{self._base()}/api/dfs/check-out/complete/{reference}",
            headers=self._headers(),
            json_body=complete_body,
        )
        url = _string_field(done, "callBackUrl")
        status = _string_field(done, "status")
        if not url:
            raise BillingPermanentError(
                f"Nagad complete returned no callBackUrl (status={status or 'none'})",
                provider=self.name,
            )
        return RemotePaymentLink(
            external_id=order,
            url=url,
            amount_minor=int(amount_minor),
            currency=SUPPORTED_CURRENCY,
        )

    async def health_check(self) -> HealthResult:
        """Configuration check only — and it says so.

        Nagad's API has no probe endpoint: every call creates or advances an order.
        A "health check" that created a payment to test connectivity would be a way to
        charge a stranger, so this verifies that the keys load and the callback is set,
        and reports that no API call was made rather than implying one succeeded.
        """
        problems: list[str] = []
        try:
            self.crypto()
        except BillingConfigurationError as exc:
            problems.append(exc.safe_message)
        if not (self.config.success_url or "").strip():
            problems.append("BILLING_CHECKOUT_SUCCESS_URL is not set")
        return HealthResult(
            connected=not problems,
            provider=self.name,
            latency_ms=0.0,
            safe_message=(
                "configuration verified (no API call was made)"
                if not problems
                else "; ".join(problems)[:200]
            ),
        )


def _string_field(data: Any, name: str) -> str:
    if not isinstance(data, dict):
        return ""
    return str(data.get(name) or "").strip()


def _timestamp() -> str:
    """Nagad's `datetime` field: `YYYYMMDDHHmmss` in the merchant's local zone."""
    from datetime import datetime, timezone

    return datetime.now(timezone.utc).strftime("%Y%m%d%H%M%S")


__all__ = [
    "COMPLETE_FIELDS",
    "CURRENCY_CODE",
    "INITIALIZE_FIELDS",
    "LIVE_BASE",
    "NagadCrypto",
    "NagadProvider",
    "SANDBOX_BASE",
    "SUPPORTED_CURRENCY",
    "canonical_string",
    "money_to_string",
    "order_id",
    "require_bdt",
]
