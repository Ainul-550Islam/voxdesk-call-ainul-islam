# File: app/db/caller_block_models.py — F9: one tenant's inbound caller blocklist
"""``caller_blocks``: the table behind "do not answer this caller".

Why this is not ``dnc_entries``
-------------------------------
``dnc_entries`` already exists and looks similar enough that folding the two
together was the obvious move. It is the wrong move:

* DNC is an **outbound** suppression list — "never *call* this person" — written
  by consent capture, compliance imports and carrier paperwork. It is checked
  before a dial and it is a regulatory artefact: releasing an entry is a
  compliance decision.
* A caller block is an **inbound** door policy — "do not *answer* this caller" —
  written by a receptionist after a nuisance call. It is enforced before an
  inbound call is admitted, it is optional, and it is routinely temporary.

Sharing a table would mean a receptionist adding a spam number could silently
suppress a lawful outbound follow-up, and a number that opted out of marketing
could be "released" by someone who never owned that decision. Two questions, two
tables, two permissions.

Only the normalised E.164 number is stored, never a raw form: a blocklist that
holds "+1 (555) 010-1234" and "+15550101234" as different rows blocks one caller
while claiming to block two.
"""

from __future__ import annotations

import uuid
from datetime import datetime, timezone

from sqlalchemy import (
    Boolean,
    DateTime,
    ForeignKey,
    Index,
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


class CallerBlock(Base):
    """A caller this tenant has decided not to answer, optionally until a date.

    ``is_active`` is the door state and ``released_at`` is the audit trail, so a
    released block is *kept* rather than deleted: "who blocked this caller, when,
    and who let them back in" is exactly the question a nuisance-caller complaint
    asks. Re-blocking a released number reactivates the same row instead of
    failing on the unique constraint, which is also why the constraint is on
    ``(tenant_id, phone_e164)`` and not on the pair plus a status column.

    ``expires_at`` exists because most blocks are temporary ("until this
    harassment complaint is dealt with"). An expired block stops being enforced
    without anybody having to remember it; it stays visible in the listing so the
    history is not lost.
    """

    __tablename__ = "caller_blocks"
    __table_args__ = (
        UniqueConstraint("tenant_id", "phone_e164", name="uq_caller_blocks_tenant_phone"),
        Index("ix_caller_blocks_tenant_active", "tenant_id", "is_active"),
        Index("ix_caller_blocks_tenant_phone", "tenant_id", "phone_e164"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=_uuid)
    tenant_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("tenants.id", ondelete="CASCADE"), nullable=False
    )
    phone_e164: Mapped[str] = mapped_column(String(32), nullable=False)
    reason: Mapped[str] = mapped_column(String(255), default="", nullable=False)
    #: How the block arrived: ``manual`` (an operator typed it), ``api`` (a
    #: machine credential with ``call:write``), or a future ``spam_report`` feed.
    source: Mapped[str] = mapped_column(String(32), default="manual", nullable=False)
    created_by: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), nullable=True)
    expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    released_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    released_by: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), nullable=True)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=_now, nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=_now, onupdate=_now, nullable=False
    )
