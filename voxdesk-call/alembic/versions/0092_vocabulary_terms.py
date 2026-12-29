"""Tenant vocabulary: product and person names boosted in speech-to-text.

Revision ID: 0092_vocabulary_terms
Revises: 0091_call_debug_pcap_metadata

P13 (accuracy). A business's own product or person names are sent to the
speech-to-text provider as boost terms, so "Dr. Rahim" or "Zenith Plus" is not
heard as an ordinary word. Each row is tenant-scoped and protected by the same
row-level-security policy shape as the other tenant tables (app/db/rls.py).

Numbered 0092 because 0091 is the current single head of the chain.
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0092_vocabulary_terms"
down_revision = "0091_call_debug_pcap_metadata"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "vocabulary_terms",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column(
            "tenant_id",
            sa.Uuid(),
            sa.ForeignKey("tenants.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("term", sa.String(length=64), nullable=False),
        sa.Column("normalized_term", sa.String(length=64), nullable=False),
        sa.Column("kind", sa.String(length=16), nullable=False, server_default="other"),
        sa.Column("boost", sa.Float(), nullable=False, server_default="2.0"),
        sa.Column("created_by_user_id", sa.Uuid(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint("tenant_id", "normalized_term", name="uq_vocabulary_terms_tenant_term"),
    )
    op.create_index("ix_vocabulary_terms_tenant_id", "vocabulary_terms", ["tenant_id"])

    op.execute(sa.text("ALTER TABLE vocabulary_terms ENABLE ROW LEVEL SECURITY"))
    op.execute(sa.text("ALTER TABLE vocabulary_terms FORCE ROW LEVEL SECURITY"))
    op.execute(
        sa.text(
            "CREATE POLICY vocabulary_terms_tenant_isolation ON vocabulary_terms "
            "USING (tenant_id::text = current_setting('app.tenant_id', true)) "
            "WITH CHECK (tenant_id::text = current_setting('app.tenant_id', true))"
        )
    )


def downgrade() -> None:
    op.execute(sa.text("DROP POLICY IF EXISTS vocabulary_terms_tenant_isolation ON vocabulary_terms"))
    op.drop_index("ix_vocabulary_terms_tenant_id", table_name="vocabulary_terms")
    op.drop_table("vocabulary_terms")
