# File: app/core/webhook_signature.py — one HMAC-SHA256 primitive for every Meta webhook
"""`X-Hub-Signature-256` verification, in one place.

WhatsApp Cloud calling (F5) and the Messenger Platform (F8) authenticate their
webhooks the same way: an HMAC-SHA256 of the **raw request body** keyed with the
app secret, sent as ``sha256=<hex>``. Two copies of that logic would drift — one
would eventually hash ``json.dumps(payload)`` instead of the bytes, pass its own
tests, and reject every real webhook.

The primitive is shared; the *codes* are not. Each provider keeps its own error
vocabulary by passing its own code strings, so a caller branching on
``WHATSAPP_SIGNATURE_INVALID`` does not have to learn a second name when Messenger
starts using the same code path.
"""

from __future__ import annotations

import hashlib
import hmac

SIGNATURE_PREFIX = "sha256="
_HEX = frozenset("0123456789abcdef")


class WebhookSignatureError(Exception):
    """A webhook that cannot be attributed to its provider. Never a pass."""

    def __init__(self, code: str, message: str, status_code: int = 403) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.status_code = status_code


def sign_sha256(raw_body: bytes, secret: str) -> str:
    """The header the provider would send. Used by tests and documentation."""
    digest = hmac.new((secret or "").encode("utf-8"), raw_body or b"", hashlib.sha256)
    return SIGNATURE_PREFIX + digest.hexdigest()


def verify_hmac_sha256(
    raw_body: bytes,
    signature_header: str,
    secret: str,
    *,
    unconfigured_code: str = "WEBHOOK_SECRET_NOT_CONFIGURED",
    missing_code: str = "WEBHOOK_SIGNATURE_MISSING",
    malformed_code: str = "WEBHOOK_SIGNATURE_MALFORMED",
    invalid_code: str = "WEBHOOK_SIGNATURE_INVALID",
) -> None:
    """Raise unless the header is the HMAC of these exact bytes.

    Fail-closed in every direction: no secret, no header, wrong prefix, wrong
    length, non-hex digest, or a digest for different bytes. The comparison is
    constant-time so a wrong signature cannot be discovered byte by byte.
    """
    key = (secret or "").strip()
    if not key:
        raise WebhookSignatureError(
            unconfigured_code,
            "The app secret is not configured, so the webhook cannot be verified.",
            503,
        )
    header = (signature_header or "").strip()
    if not header:
        raise WebhookSignatureError(missing_code, "The webhook carried no signature header.")
    if not header.startswith(SIGNATURE_PREFIX):
        raise WebhookSignatureError(
            malformed_code, "The signature header is not an sha256 digest."
        )
    digest = header[len(SIGNATURE_PREFIX):].strip().lower()
    if len(digest) != 64 or any(ch not in _HEX for ch in digest):
        raise WebhookSignatureError(
            malformed_code, "The signature header is not a 64-character hex digest."
        )
    expected = hmac.new(key.encode("utf-8"), raw_body or b"", hashlib.sha256).hexdigest()
    if not hmac.compare_digest(expected, digest):
        raise WebhookSignatureError(
            invalid_code, "The webhook signature does not match the request body."
        )
