"""Knowledge gaps: the questions the agent could not answer.

Revision ID: 0098_knowledge_gaps
Revises: 0097_bd_payment_providers
Create Date: 2026-12-30

One table, and the three constraints that make it useful rather than noisy:

``UNIQUE (tenant_id, question_hash)``
    The table aggregates. Ten callers asking the same thing is one row with
    ``occurrences = 10``, because the operator's job is to write the missing
    answer once. The hash is taken over the **redacted, normalised** text, so
    "Do you take Bkash?" and "do you take bkash" are one gap, and two different
    questions never collide.

``last_call_id`` is ``ON DELETE SET NULL``
    Deleting a call (a retention policy, a GDPR erasure) must not delete the
    evidence that a question keeps going unanswered. The link goes, the gap
    stays.

``question`` holds redacted text only
    The service redacts before the row is constructed (e-mail, SSN, Luhn cards,
    phones via the canonical redactor, plus Bangladesh local mobile numbers),
    so no code path inserts a raw utterance. A caller's *name* is not detectable
    by any regex, and that limitation is stated in the feature's write-up rather
    than papered over here.
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0098_knowledge_gaps"
down_revision = "0097_bd_payment_providers"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "knowledge_gaps",
        sa.Column("id", sa.UUID(as_uuid=True), primary_key=True, nullable=False),
        sa.Column(
            "tenant_id",
            sa.UUID(as_uuid=True),
            sa.ForeignKey("tenants.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("question", sa.Text(), nullable=False),
        sa.Column("question_hash", sa.String(length=64), nullable=False),
        sa.Column("occurrences", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("status", sa.String(length=16), nullable=False, server_default="open"),
        sa.Column("channel", sa.String(length=16), nullable=False, server_default="voice"),
        sa.Column("locale", sa.String(length=16), nullable=True),
        sa.Column(
            "last_call_id",
            sa.UUID(as_uuid=True),
            sa.ForeignKey("calls.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column("agent_id", sa.UUID(as_uuid=True), nullable=True),
        sa.Column(
            "first_seen_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.Column(
            "last_seen_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.Column("resolved_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "resolved_by",
            sa.UUID(as_uuid=True),
            sa.ForeignKey("users.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column(
            "resolution_note", sa.String(length=500), nullable=False, server_default=""
        ),
        sa.UniqueConstraint(
            "tenant_id", "question_hash", name="uq_knowledge_gaps_tenant_hash"
        ),
    )
    op.create_index(
        "ix_knowledge_gaps_tenant_status", "knowledge_gaps", ["tenant_id", "status"]
    )
    op.create_index(
        "ix_knowledge_gaps_tenant_last_seen",
        "knowledge_gaps",
        ["tenant_id", "last_seen_at"],
    )


def downgrade() -> None:
    op.drop_index("ix_knowledge_gaps_tenant_last_seen", table_name="knowledge_gaps")
    op.drop_index("ix_knowledge_gaps_tenant_status", table_name="knowledge_gaps")
    op.drop_table("knowledge_gaps")
