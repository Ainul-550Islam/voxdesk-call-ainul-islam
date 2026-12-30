# File: app/db/knowledge_gap_models.py — F16: questions the agent could not answer
"""``knowledge_gaps``: what the business could not answer, aggregated per question.

Why a table and not a log line
------------------------------
The agent already *knows* when it is guessing-adjacent: `answer_question` has one
branch that returns ``ok: False`` with "I do not have that on file". Until this
table existed, that branch was a dead end — the caller heard an apology, the
tenant had no idea what was missing, and the knowledge base never improved.

One row per distinct question, not per utterance. A question ten callers asked is
one gap with ``occurrences = 10``, because the operator's job is to write the
missing document once, not to read ten rows. The dedupe key is a hash of the
*normalised redacted* text, so "Do you take Bkash?" and "do you take bkash" are
the same gap while two different questions never collide.

Why the text is redacted before it is stored
--------------------------------------------
A caller's unanswered question is the most PII-dense sentence in the whole
product: "ami 01712345678 number theke call korchi, my email is karim@x.com"
is a normal thing to say when nobody answers you. The redaction happens in
`app/knowledge_ops/gaps.py` *before* the row is built, so there is no code path
that writes an unredacted question to this table — the column never holds a
phone number, an e-mail, a card or an SSN. What it cannot do (a caller's name,
their address, a policy number in free text) is written down in the feature's
"not verified" list rather than claimed away.
"""

from __future__ import annotations

import uuid
from datetime import datetime, timezone

from sqlalchemy import (
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy import Uuid as UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.db.models import Base


def _uuid() -> uuid.UUID:
    return uuid.uuid4()


def _now() -> datetime:
    return datetime.now(timezone.utc)


#: ``open``   -- nobody has dealt with it
#: ``resolved`` -- the tenant added the answer to its knowledge base
#: ``dismissed`` -- deliberately not answering this (out of scope, one-off, spam)
GAP_STATUS_OPEN = "open"
GAP_STATUS_RESOLVED = "resolved"
GAP_STATUS_DISMISSED = "dismissed"
GAP_STATUSES = (GAP_STATUS_OPEN, GAP_STATUS_RESOLVED, GAP_STATUS_DISMISSED)


class KnowledgeGap(Base):
    """One unanswered question, aggregated across every time it was asked.

    ``question`` is redacted and truncated; ``question_hash`` is what makes the
    aggregation possible and is also what a resolved gap is matched against when
    the same question comes back. ``first_seen_at`` / ``last_seen_at`` bound the
    window, and ``occurrences`` makes "how often" a number rather than an
    impression.

    A resolved gap that is asked again is **reopened** rather than left resolved:
    the tenant marked it as handled, a caller then hit it, so the answer did not
    make it into the knowledge base. The resolution note is kept, because "we
    said we would add this in March" is useful context the second time.
    """

    __tablename__ = "knowledge_gaps"
    __table_args__ = (
        UniqueConstraint(
            "tenant_id", "question_hash", name="uq_knowledge_gaps_tenant_hash"
        ),
        Index("ix_knowledge_gaps_tenant_status", "tenant_id", "status"),
        Index("ix_knowledge_gaps_tenant_last_seen", "tenant_id", "last_seen_at"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=_uuid)
    tenant_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("tenants.id", ondelete="CASCADE"), nullable=False
    )
    #: Redacted text. Never the raw utterance -- see the module docstring.
    question: Mapped[str] = mapped_column(Text, nullable=False)
    question_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    occurrences: Mapped[int] = mapped_column(Integer, default=1, nullable=False)
    status: Mapped[str] = mapped_column(String(16), default=GAP_STATUS_OPEN, nullable=False)
    #: voice | chat -- where the question was asked. Kept because the fix differs:
    #: a voice gap often needs a short spoken FAQ, a chat gap a document.
    channel: Mapped[str] = mapped_column(String(16), default="voice", nullable=False)
    locale: Mapped[str | None] = mapped_column(String(16), nullable=True)
    #: The last call that hit this gap, for "let me listen to it". SET NULL so
    #: deleting a call does not delete the evidence that a gap exists.
    last_call_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("calls.id", ondelete="SET NULL"), nullable=True
    )
    #: Which agent could not answer, so a fleet of agents is not blamed as one.
    agent_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), nullable=True)
    first_seen_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=_now, nullable=False
    )
    last_seen_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=_now, nullable=False
    )
    resolved_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    resolved_by: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), nullable=True)
    resolution_note: Mapped[str] = mapped_column(String(500), default="", nullable=False)
