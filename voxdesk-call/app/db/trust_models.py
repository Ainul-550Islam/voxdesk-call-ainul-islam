# File: app/db/trust_models.py — Promise Ledger, Caller Receipt, Truth Guard tables
"""Tables for the trust layer: promises, receipts, corrections, claim checks.

Four tables, one migration each (0098, 0099, 0100):

* ``call_promises``     — what the agent promised the caller, when it is due,
                          and whether it was kept. (P2, Promise Ledger)
* ``call_receipts``     — the caller-facing receipt and the hash of the signed,
                          expiring public link that exposes it. (P3)
* ``receipt_corrections`` — a caller's correction/dispute of one receipt field.
                          Accepting one mints a regression test row, which is how
                          "fixed once, never again" is enforced rather than
                          promised. (P3)
* ``claim_checks``      — the Truth Guard's per-sentence verdicts: what the agent
                          said, whether it was supported, and how long the check
                          took. Real-time rows block the sentence before TTS;
                          ``mode='posthoc'`` rows are the audit trail for
                          speech-to-speech audio we cannot intercept. (P4)

Every table is tenant-scoped, carries ``tenant_id`` with an index, and gets the
standard ``<table>_tenant_isolation`` RLS policy in its migration. Nothing here
stores a raw token: the public receipt link is kept as a SHA-256 hash so a
database read cannot reconstruct a working URL.
"""

from __future__ import annotations

import uuid
from datetime import datetime, timezone
from typing import Any

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    JSON,
    Numeric,
    String,
    Text,
    UniqueConstraint,
    Uuid,
    func,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.db.models import Base

PROMISE_STATUSES = ("pending", "kept", "breached", "disputed", "cancelled")
PROMISE_CATEGORIES = ("callback", "refund", "quote", "availability", "follow_up", "other")
RECEIPT_STATUSES = ("draft", "published", "blocked", "revoked")
RECEIPT_GATE_STATUSES = ("pending", "passed", "blocked")
CORRECTION_STATUSES = ("open", "accepted", "rejected", "disputed")
CLAIM_VERDICTS = ("supported", "unsupported")
CLAIM_MODES = ("realtime", "posthoc")
PAYMENT_STATUSES = ("created", "link_sent", "paid", "failed", "expired")


def utcnow() -> datetime:
    """Naive UTC, matching the rest of the schema (``DateTime`` without tz)."""
    return datetime.now(timezone.utc).replace(tzinfo=None)


def _in_list(values: tuple[str, ...]) -> str:
    return "(" + ",".join(f"'{value}'" for value in values) + ")"


class CallPromise(Base):
    """One promise the agent made on one call (P2)."""

    __tablename__ = "call_promises"

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    tenant_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("tenants.id", ondelete="CASCADE"), nullable=False, index=True
    )
    call_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("calls.id", ondelete="CASCADE"), nullable=False, index=True
    )
    #: The sentence as the caller heard it, verbatim. The receipt quotes this,
    #: never a rewrite: a promise the caller cannot recognise is not evidence.
    promise_text: Mapped[str] = mapped_column(Text, nullable=False)
    #: The narrower phrase that carried the promise ("কাল ১০টায় ফোন করব"), so the
    #: receipt can highlight the part that matters.
    quote: Mapped[str] = mapped_column(Text, nullable=False, default="")
    category: Mapped[str] = mapped_column(String(16), nullable=False, default="other")
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="pending")
    #: ``bn`` or ``en``. Detection is language-tagged because Bangla deadlines
    #: ("কাল সকালে", "আগামীকাল") and English ones ("tomorrow morning") resolve
    #: through different parsers and must not silently borrow each other's rules.
    language: Mapped[str] = mapped_column(String(8), nullable=False, default="en")
    due_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    confidence: Mapped[float] = mapped_column(Float, nullable=False, default=0.0)
    turn_index: Mapped[int | None] = mapped_column(Integer, nullable=True)
    #: Tenant-scoped idempotency: ``{call_id}:{sha256(text|category)[:32]}``.
    #: Re-extracting a transcript updates the row it already made.
    dedupe_key: Mapped[str] = mapped_column(String(200), nullable=False)
    detected_at: Mapped[datetime] = mapped_column(
        DateTime, nullable=False, default=utcnow, server_default=func.now()
    )
    breached_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    resolved_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    resolution_note: Mapped[str] = mapped_column(Text, nullable=False, default="")
    detail: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False, default=dict)
    created_at: Mapped[datetime] = mapped_column(
        DateTime, nullable=False, default=utcnow, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime, nullable=False, default=utcnow, onupdate=utcnow, server_default=func.now()
    )

    __table_args__ = (
        UniqueConstraint("tenant_id", "dedupe_key", name="uq_call_promise_dedupe"),
        CheckConstraint(f"status IN {_in_list(PROMISE_STATUSES)}", name="ck_call_promise_status"),
        CheckConstraint(
            f"category IN {_in_list(PROMISE_CATEGORIES)}", name="ck_call_promise_category"
        ),
        CheckConstraint("confidence >= 0 AND confidence <= 1", name="ck_call_promise_confidence"),
        Index("ix_call_promises_tenant_status", "tenant_id", "status"),
        Index("ix_call_promises_tenant_due", "tenant_id", "due_at"),
        Index("ix_call_promises_call", "call_id", "status"),
    )


class CallReceipt(Base):
    """The receipt a caller can open, and the hash of its public link (P3)."""

    __tablename__ = "call_receipts"

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    tenant_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("tenants.id", ondelete="CASCADE"), nullable=False, index=True
    )
    call_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("calls.id", ondelete="CASCADE"), nullable=False, index=True
    )
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="draft")
    #: ``sha256(token)`` hex. The token itself is returned once, to the sender.
    token_hash: Mapped[str | None] = mapped_column(String(64), nullable=True, unique=True)
    token_expires_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    #: What the caller sees: summary, promises, and the facts we are allowed to
    #: disclose. Built by ``app.trust.receipts.build_payload``.
    payload: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False, default=dict)
    truth_gate_status: Mapped[str] = mapped_column(String(16), nullable=False, default="pending")
    gate_blockers: Mapped[list[Any]] = mapped_column(JSON, nullable=False, default=list)
    published_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    #: An override is a named human accepting responsibility for publishing a
    #: receipt the gate blocked. It is audit-logged; it is never silent.
    override_by: Mapped[str | None] = mapped_column(String(120), nullable=True)
    override_reason: Mapped[str] = mapped_column(Text, nullable=False, default="")
    created_at: Mapped[datetime] = mapped_column(
        DateTime, nullable=False, default=utcnow, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime, nullable=False, default=utcnow, onupdate=utcnow, server_default=func.now()
    )

    __table_args__ = (
        UniqueConstraint("tenant_id", "call_id", name="uq_call_receipt_call"),
        CheckConstraint(f"status IN {_in_list(RECEIPT_STATUSES)}", name="ck_call_receipt_status"),
        CheckConstraint(
            f"truth_gate_status IN {_in_list(RECEIPT_GATE_STATUSES)}",
            name="ck_call_receipt_gate",
        ),
        Index("ix_call_receipts_tenant_status", "tenant_id", "status"),
        Index("ix_call_receipts_tenant_published", "tenant_id", "published_at"),
    )


class ReceiptCorrection(Base):
    """A caller's correction or dispute of one receipt field (P3)."""

    __tablename__ = "receipt_corrections"

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    tenant_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("tenants.id", ondelete="CASCADE"), nullable=False, index=True
    )
    receipt_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("call_receipts.id", ondelete="CASCADE"), nullable=False, index=True
    )
    field: Mapped[str] = mapped_column(String(40), nullable=False)
    previous_value: Mapped[str] = mapped_column(Text, nullable=False, default="")
    corrected_value: Mapped[str] = mapped_column(Text, nullable=False, default="")
    reason: Mapped[str] = mapped_column(Text, nullable=False, default="")
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="open")
    #: Who reported it, in the caller's own terms. No email, no phone: the
    #: public endpoint must not become a PII collector.
    reporter: Mapped[str] = mapped_column(String(120), nullable=False, default="")
    #: Name of the regression test minted when the correction is accepted.
    regression_test: Mapped[str | None] = mapped_column(String(240), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime, nullable=False, default=utcnow, server_default=func.now()
    )
    resolved_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)

    __table_args__ = (
        CheckConstraint(
            f"status IN {_in_list(CORRECTION_STATUSES)}", name="ck_receipt_correction_status"
        ),
        Index("ix_receipt_corrections_tenant_status", "tenant_id", "status"),
    )


class ClaimCheck(Base):
    """One Truth Guard verdict for one sentence (P4)."""

    __tablename__ = "claim_checks"

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    tenant_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("tenants.id", ondelete="CASCADE"), nullable=False, index=True
    )
    call_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid, ForeignKey("calls.id", ondelete="CASCADE"), nullable=True, index=True
    )
    mode: Mapped[str] = mapped_column(String(12), nullable=False, default="realtime")
    sentence: Mapped[str] = mapped_column(Text, nullable=False)
    verdict: Mapped[str] = mapped_column(String(16), nullable=False)
    #: Why: missing source, no such price, no booking row, expired quote...
    reasons: Mapped[list[Any]] = mapped_column(JSON, nullable=False, default=list)
    latency_ms: Mapped[float] = mapped_column(Float, nullable=False, default=0.0)
    #: True when the guard actually withheld the sentence from TTS.
    blocked: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime, nullable=False, default=utcnow, server_default=func.now()
    )

    __table_args__ = (
        CheckConstraint(f"verdict IN {_in_list(CLAIM_VERDICTS)}", name="ck_claim_check_verdict"),
        CheckConstraint(f"mode IN {_in_list(CLAIM_MODES)}", name="ck_claim_check_mode"),
        CheckConstraint("latency_ms >= 0", name="ck_claim_check_latency"),
        Index("ix_claim_checks_tenant_created", "tenant_id", "created_at"),
        Index("ix_claim_checks_call_mode", "call_id", "mode"),
    )



class PaymentIntent(Base):
    """One bKash payment link and its verified outcome (P5).

    ``status`` becomes ``paid`` in exactly one place: ``app.trust.payments
    .handle_callback``, after the provider itself confirms the payment. A receipt
    of a browser redirect is not a payment; a ``status=success`` query string is
    not a payment. Nothing else in the codebase writes ``paid``.

    No PIN, OTP or card field exists on this table by design: bKash's hosted page
    collects those, and we never see them.
    """

    __tablename__ = "payment_intents"

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    tenant_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("tenants.id", ondelete="CASCADE"), nullable=False, index=True
    )
    call_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid, ForeignKey("calls.id", ondelete="CASCADE"), nullable=True, index=True
    )
    promise_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid, ForeignKey("call_promises.id", ondelete="SET NULL"), nullable=True
    )
    provider: Mapped[str] = mapped_column(String(24), nullable=False, default="bkash")
    amount_bdt: Mapped[float] = mapped_column(Numeric(12, 2), nullable=False)
    currency: Mapped[str] = mapped_column(String(3), nullable=False, default="BDT")
    #: ``merchantInvoiceNumber`` -- unique per tenant, and the idempotency anchor
    #: for the provider: bKash rejects a reused invoice instead of double-charging.
    invoice_number: Mapped[str] = mapped_column(String(64), nullable=False)
    idempotency_key: Mapped[str] = mapped_column(String(200), nullable=False)
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="created")
    provider_payment_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    provider_trx_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    checkout_url: Mapped[str] = mapped_column(Text, nullable=False, default="")
    #: Where the link went. Stored because an SMS that failed to send must be
    #: visible as such; redacted in logs by ``phone.redact``.
    payer_msisdn: Mapped[str] = mapped_column(String(32), nullable=False, default="")
    expires_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    paid_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    last_verified_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    #: Provider's own verdict, trimmed. Never holds a credential or a token.
    provider_state: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False, default=dict)
    created_at: Mapped[datetime] = mapped_column(
        DateTime, nullable=False, default=utcnow, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime, nullable=False, default=utcnow, onupdate=utcnow, server_default=func.now()
    )

    __table_args__ = (
        UniqueConstraint("tenant_id", "invoice_number", name="uq_payment_intent_invoice"),
        UniqueConstraint("tenant_id", "idempotency_key", name="uq_payment_intent_idem"),
        CheckConstraint(f"status IN {_in_list(PAYMENT_STATUSES)}", name="ck_payment_intent_status"),
        CheckConstraint("amount_bdt > 0", name="ck_payment_intent_amount"),
        CheckConstraint("currency = 'BDT'", name="ck_payment_intent_currency"),
        Index("ix_payment_intents_tenant_status", "tenant_id", "status"),
        Index("ix_payment_intents_tenant_created", "tenant_id", "created_at"),
        Index("ix_payment_intents_provider_payment", "provider_payment_id"),
    )


__all__ = [
    "CLAIM_MODES",
    "CLAIM_VERDICTS",
    "CORRECTION_STATUSES",
    "CallPromise",
    "CallReceipt",
    "ClaimCheck",
    "PAYMENT_STATUSES",
    "PROMISE_CATEGORIES",
    "PROMISE_STATUSES",
    "RECEIPT_GATE_STATUSES",
    "RECEIPT_STATUSES",
    "PaymentIntent",
    "ReceiptCorrection",
    "utcnow",
]
