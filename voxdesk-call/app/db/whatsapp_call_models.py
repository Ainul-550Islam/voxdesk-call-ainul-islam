# File: app/db/whatsapp_call_models.py — F5: WhatsApp Cloud calling bindings + events
"""Two tables for WhatsApp Cloud calling.

``whatsapp_call_bindings`` maps a Meta *business phone number id* to the tenant
and agent that should answer it. The phone id is Meta's own identifier — a string
like ``102290129340398`` — and it is the only thing an inbound calling webhook
carries that identifies the business, so it is the lookup key. It is unique
across the platform: two tenants cannot both claim the same WhatsApp number, and
a duplicate insert must fail rather than silently route calls to whichever row
was written last.

``whatsapp_call_events`` is the idempotency ledger. Meta documents **no
exactly-once delivery and no ordering guarantee** for calling webhooks, so a
duplicate ``connect`` is normal traffic, not an attack. The unique constraint on
``(call_id, event, event_timestamp)`` is what makes a retry a no-op: the second
insert loses, and the handler answers 200 without acting twice.

Both live here rather than being appended to ``retell_models.py`` for the same
reason ``call_link_models.py`` does: that module is at the distinct-line-ratio
limit of the repository's no-filler guard.
"""

from __future__ import annotations

import uuid
from datetime import datetime, timezone

from sqlalchemy import (
    BigInteger,
    Boolean,
    DateTime,
    ForeignKey,
    Index,
    JSON,
    String,
    UniqueConstraint,
)
from sqlalchemy import Uuid as UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.db.models import Base


def _uuid() -> uuid.UUID:
    return uuid.uuid4()


def _now() -> datetime:
    return datetime.now(timezone.utc)


class WhatsAppCallBinding(Base):
    """Which tenant answers calls to a given WhatsApp business phone number."""

    __tablename__ = "whatsapp_call_bindings"
    __table_args__ = (
        UniqueConstraint("phone_number_id", name="uq_whatsapp_call_bindings_number"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=_uuid)
    tenant_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("tenants.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    environment_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("environments.id", ondelete="SET NULL"),
        nullable=True,
    )
    #: Meta's business phone number id, not the E.164 number.
    phone_number_id: Mapped[str] = mapped_column(String(64), nullable=False)
    #: The E.164 number as it is shown to people, e.g. ``+14155238886``.
    display_number: Mapped[str] = mapped_column(String(32), default="", nullable=False)
    agent_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("agents.id", ondelete="SET NULL"),
        nullable=True,
    )
    label: Mapped[str] = mapped_column(String(120), default="", nullable=False)
    enabled: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    created_by: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("users.id", ondelete="SET NULL"),
        nullable=True,
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=_now, nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=_now, onupdate=_now, nullable=False
    )


class WhatsAppCallEvent(Base):
    """One row per distinct calling webhook event — the idempotency ledger."""

    __tablename__ = "whatsapp_call_events"
    __table_args__ = (
        UniqueConstraint(
            "call_id", "event", "event_timestamp", name="uq_whatsapp_call_events_dedup"
        ),
        Index("ix_whatsapp_call_events_tenant_call", "tenant_id", "call_id"),
        Index("ix_whatsapp_call_events_tenant_created", "tenant_id", "created_at"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=_uuid)
    tenant_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("tenants.id", ondelete="CASCADE"),
        nullable=False,
    )
    binding_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("whatsapp_call_bindings.id", ondelete="SET NULL"),
        nullable=True,
    )
    #: Meta's call id, ``wacid.…``. Not a phone number id.
    call_id: Mapped[str] = mapped_column(String(128), nullable=False, index=True)
    event: Mapped[str] = mapped_column(String(24), nullable=False)
    direction: Mapped[str] = mapped_column(String(24), default="", nullable=False)
    #: Meta sends the event time as a string of Unix seconds; ``None`` when absent,
    #: and it takes part in the dedupe key, so a missing timestamp is stored as 0
    #: rather than NULL (two NULLs are not equal in SQL, and the second copy of a
    #: duplicate would insert).
    event_timestamp: Mapped[int] = mapped_column(BigInteger, default=0, nullable=False)
    from_number: Mapped[str] = mapped_column(String(32), default="", nullable=False)
    to_number: Mapped[str] = mapped_column(String(32), default="", nullable=False)
    status: Mapped[str] = mapped_column(String(32), default="", nullable=False)
    duration_seconds: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    #: What we did in response: ``reject``, ``none``, or ``ignored``.
    action: Mapped[str] = mapped_column(String(24), default="none", nullable=False)
    #: Why — ``media_bridge_not_implemented``, ``provider_not_configured``, …
    action_status: Mapped[str] = mapped_column(String(48), default="", nullable=False)
    #: The parsed event without the SDP (large, and bearer-ish).
    payload: Mapped[dict] = mapped_column(JSON, default=dict, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=_now, nullable=False
    )
