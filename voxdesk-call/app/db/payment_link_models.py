# File: app/db/payment_link_models.py — F12: what a tenant charges, and what was sent
"""Two tables: the tenant's payment catalogue, and every link the agent sent.

Why a catalogue instead of an amount the model supplies
------------------------------------------------------
The tool that sends a payment link runs inside a live call, and its arguments come
from a language model. If the model could name an amount, a prompt injection or a
misheard number would charge a caller the wrong money — and the caller would have
already paid before anybody noticed. So the model names an **option** ("diagnostic
fee", "deposit") and the amount is read from this table, which only the tenant's
dashboard can write. An option the tenant did not configure does not exist.

``amount_minor`` is an integer in the currency's minor unit (cents, poisha) for the
same reason the rest of the billing layer uses minor units: floats and money do not
mix, and every rounding decision has to be somebody's explicit one.

Why a ledger as well
--------------------
"The agent asked for money" is a claim that must be answerable later: which call,
which option, which amount, which provider, which URL, and did the text actually
leave. `payment_links` is that record. It is *not* a payment record — nothing in
F12 marks anything paid. Only a verified provider event may do that, and F12 does
not consume one.
"""

from __future__ import annotations

import enum
import uuid
from datetime import datetime

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Integer,
    String,
    Text,
    UniqueConstraint,
    func,
)
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.db.models import Base

#: Upper bound on a single charge, in minor units: 1,000,000.00 of any currency.
#: Not a business rule — a fat-finger guard on a dashboard form that a voice agent
#: will then read out loud to a stranger.
MAX_AMOUNT_MINOR = 100_000_000


class PaymentLinkStatus(str, enum.Enum):
    """Where one link got to. `sent` means the SMS was accepted, nothing more."""

    #: Created at the provider and stored locally, but the SMS did not go out.
    SEND_FAILED = "send_failed"
    #: Created and texted to the caller. The URL is real; payment is not claimed.
    SENT = "sent"
    #: Provider refused or the configuration is wrong. No URL exists.
    FAILED = "failed"


class PaymentOption(Base):
    """One thing this tenant charges for, at one price."""

    __tablename__ = "payment_options"
    __table_args__ = (
        UniqueConstraint("tenant_id", "key", name="uq_payment_options_tenant_key"),
        CheckConstraint("amount_minor > 0", name="ck_payment_options_amount_positive"),
        CheckConstraint(
            f"amount_minor <= {MAX_AMOUNT_MINOR}", name="ck_payment_options_amount_ceiling"
        ),
        CheckConstraint("length(currency) = 3", name="ck_payment_options_currency_length"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    tenant_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("tenants.id", ondelete="CASCADE"), index=True, nullable=False
    )
    #: The name the model uses. Lower-case, one word: a key is matched exactly so a
    #: plausible paraphrase cannot silently select a different price.
    key: Mapped[str] = mapped_column(String(48), nullable=False)
    #: What the tenant calls it. Read out to the caller, so it is human text.
    label: Mapped[str] = mapped_column(String(120), nullable=False)
    description: Mapped[str] = mapped_column(Text, default="", nullable=False)
    amount_minor: Mapped[int] = mapped_column(Integer, nullable=False)
    currency: Mapped[str] = mapped_column(String(3), default="USD", nullable=False)
    #: Retiring an option keeps the history: links already sent still resolve.
    active: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )

    def __repr__(self) -> str:  # pragma: no cover - debugging aid
        return (
            f"PaymentOption(tenant={self.tenant_id}, key={self.key!r}, "
            f"{self.amount_minor} {self.currency})"
        )


class PaymentLink(Base):
    """One link created for one call. Idempotent per (tenant, call, option)."""

    __tablename__ = "payment_links"
    __table_args__ = (
        UniqueConstraint("tenant_id", "idempotency_key", name="uq_payment_links_idempotency"),
        CheckConstraint("amount_minor > 0", name="ck_payment_links_amount_positive"),
        CheckConstraint(
            "status IN ('sent', 'send_failed', 'failed')", name="ck_payment_links_status"
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    tenant_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("tenants.id", ondelete="CASCADE"), index=True, nullable=False
    )
    #: Nullable: a link may be created from the dashboard, not only mid-call.
    call_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("calls.id", ondelete="SET NULL"), nullable=True, index=True
    )
    option_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("payment_options.id", ondelete="SET NULL"), nullable=True
    )
    #: Denormalised, because the option row may be deleted and the history must
    #: still say what was charged.
    option_key: Mapped[str] = mapped_column(String(48), nullable=False)
    label: Mapped[str] = mapped_column(String(120), default="", nullable=False)
    amount_minor: Mapped[int] = mapped_column(Integer, nullable=False)
    currency: Mapped[str] = mapped_column(String(3), nullable=False)
    provider: Mapped[str] = mapped_column(String(24), default="", nullable=False)
    external_id: Mapped[str] = mapped_column(String(120), default="", nullable=False)
    #: The provider's URL, stored verbatim. Never rendered from a template.
    url: Mapped[str] = mapped_column(String(512), default="", nullable=False)
    status: Mapped[str] = mapped_column(String(16), nullable=False)
    idempotency_key: Mapped[str] = mapped_column(String(160), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    sent_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    def __repr__(self) -> str:  # pragma: no cover - debugging aid
        # Deliberately no URL: a repr ends up in logs and tracebacks, and a payment
        # link in a log is a payment link somebody else can open.
        return (
            f"PaymentLink(tenant={self.tenant_id}, option={self.option_key!r}, "
            f"{self.amount_minor} {self.currency}, status={self.status})"
        )


__all__ = [
    "MAX_AMOUNT_MINOR",
    "PaymentLink",
    "PaymentLinkStatus",
    "PaymentOption",
]
