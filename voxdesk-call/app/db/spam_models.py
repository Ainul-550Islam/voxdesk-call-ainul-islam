"""P20 spam shield: caller allow/block entries and every screening decision that blocked or flagged a call."""

from __future__ import annotations

import uuid
from datetime import datetime, timezone

from sqlalchemy import Boolean, DateTime, ForeignKey, Index, String
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.db.models import Base


def _uuid() -> uuid.UUID:
    return uuid.uuid4()


def _now() -> datetime:
    return datetime.now(timezone.utc)


class BlockedCaller(Base):
    """A manual or automatic allow/block entry. Removing an entry sets ``removed_at``; rows are kept."""

    __tablename__ = "blocked_callers"
    __table_args__ = (
        Index("ix_blocked_callers_tenant_id", "tenant_id"),
        Index("ix_blocked_callers_tenant_phone", "tenant_id", "phone_e164"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=_uuid)
    tenant_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("tenants.id", ondelete="CASCADE"), nullable=False
    )
    phone_e164: Mapped[str] = mapped_column(String(32), nullable=False)
    list_kind: Mapped[str] = mapped_column(String(8), nullable=False)  # allow | block
    reason: Mapped[str] = mapped_column(String(120), nullable=False, default="")
    source: Mapped[str] = mapped_column(String(16), nullable=False, default="manual")  # manual | auto
    created_by_user_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=_now)
    removed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    removed_by_user_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), nullable=True)


class SpamEvent(Base):
    """One screening decision that blocked or flagged an inbound call. Allowed calls are not logged here."""

    __tablename__ = "spam_events"
    __table_args__ = (
        Index("ix_spam_events_tenant_id", "tenant_id"),
        Index("ix_spam_events_call_sid", "call_sid"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=_uuid)
    tenant_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("tenants.id", ondelete="CASCADE"), nullable=False
    )
    call_sid: Mapped[str] = mapped_column(String(64), nullable=False)
    from_number: Mapped[str] = mapped_column(String(32), nullable=False)
    to_number: Mapped[str] = mapped_column(String(32), nullable=False)
    decision: Mapped[str] = mapped_column(String(16), nullable=False)  # blocked | flagged
    rule: Mapped[str] = mapped_column(String(64), nullable=False)
    detail: Mapped[str] = mapped_column(String(300), nullable=False, default="")
    reversed: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    reversed_by_user_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=_now)
