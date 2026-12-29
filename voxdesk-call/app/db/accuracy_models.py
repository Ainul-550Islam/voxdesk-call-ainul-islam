"""P13 accuracy models: tenant vocabulary used to boost speech-to-text."""

from __future__ import annotations

import uuid
from datetime import datetime, timezone

from sqlalchemy import DateTime, Float, ForeignKey, Index, String, UniqueConstraint
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.db.models import Base


def _uuid() -> uuid.UUID:
    return uuid.uuid4()


class VocabularyTerm(Base):
    """A product or person name the speech-to-text provider should favour.

    ``normalized_term`` is the casefolded, whitespace-collapsed form. The unique
    constraint on (tenant_id, normalized_term) stops the same name being stored
    twice with different capitalisation.
    """

    __tablename__ = "vocabulary_terms"
    __table_args__ = (
        UniqueConstraint("tenant_id", "normalized_term", name="uq_vocabulary_terms_tenant_term"),
        Index("ix_vocabulary_terms_tenant_id", "tenant_id"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=_uuid)
    tenant_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("tenants.id", ondelete="CASCADE"), nullable=False
    )
    term: Mapped[str] = mapped_column(String(64), nullable=False)
    normalized_term: Mapped[str] = mapped_column(String(64), nullable=False)
    kind: Mapped[str] = mapped_column(String(16), nullable=False, default="other")
    boost: Mapped[float] = mapped_column(Float, nullable=False, default=2.0)
    created_by_user_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=lambda: datetime.now(timezone.utc)
    )
