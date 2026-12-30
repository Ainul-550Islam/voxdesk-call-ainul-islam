# File: app/db/call_link_models.py — F3: the public call-link table
"""The `call_links` table, kept out of `retell_models.py` on purpose.

That module is already ~1400 lines of repetitive column definitions, and adding
one more tenant-scoped table pushed it past the repository's distinct-line
ratio guard — a real signal that the file has stopped being readable, not a
threshold to widen. This module imports the same ``Base`` so the table lands in
the same metadata and the same migration graph.

Only the SHA-256 of a link key is stored (like ``PublicWidgetKey``): the row can
verify a key and can never reproduce it.
"""
from __future__ import annotations

import uuid
from datetime import date, datetime, timezone
from enum import Enum as PyEnum

from sqlalchemy import (
    Date,
    DateTime,
    ForeignKey,
    Index,
    Integer,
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


class CallLinkStatusEnum(str, PyEnum):
    """Lifecycle of a public call link. Revoked is terminal; expired is derived."""

    ACTIVE = "active"
    REVOKED = "revoked"
    EXPIRED = "expired"


class CallLink(Base):
    """A shareable public link (`vdcl_...`) that starts a web call for an anonymous visitor.

    Only the SHA-256 of the key is stored (like ``PublicWidgetKey``), so the row
    can verify a key and never reproduce it. The link carries its own
    ``max_call_seconds``/``daily_call_cap`` because nobody upstream polices a
    public visitor; the daily counter lives on the row so a cap check is one
    integer comparison on a public path.
    """

    __tablename__ = "call_links"
    __table_args__ = (
        UniqueConstraint("key_hash", name="uq_call_links_key_hash"),
        Index("ix_call_links_tenant_id", "tenant_id"),
        Index("ix_call_links_tenant_status", "tenant_id", "status"),
        Index("ix_call_links_prefix", "key_prefix"),
        Index("ix_call_links_agent", "tenant_id", "agent_id"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=_uuid)
    tenant_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("tenants.id", ondelete="CASCADE"),
        nullable=False,
    )
    environment_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("environments.id", ondelete="SET NULL"),
        nullable=True,
    )
    agent_id: Mapped[str] = mapped_column(String(120), nullable=False)
    label: Mapped[str] = mapped_column(String(200), nullable=False, default="")
    key_prefix: Mapped[str] = mapped_column(String(40), nullable=False)
    key_hash: Mapped[str] = mapped_column(String(128), nullable=False)
    status: Mapped[str] = mapped_column(
        String(24), nullable=False, default=CallLinkStatusEnum.ACTIVE.value
    )
    max_call_seconds: Mapped[int] = mapped_column(Integer, nullable=False, default=300)
    daily_call_cap: Mapped[int] = mapped_column(Integer, nullable=False, default=50)
    daily_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    daily_count_date: Mapped[date | None] = mapped_column(Date, nullable=True)
    total_calls: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    allowed_origins: Mapped[list] = mapped_column(JSON, nullable=False, default=list)
    created_by: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    revoked_by: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    revoke_reason: Mapped[str | None] = mapped_column(String(255), nullable=True)
    expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    last_used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    last_used_ip: Mapped[str | None] = mapped_column(String(64), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_now
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_now, onupdate=_now
    )
