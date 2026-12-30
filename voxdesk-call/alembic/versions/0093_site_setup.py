"""Website instant setup drafts (Part 5 / P18).

Revision ID: 0093_site_setup
Revises: 0092_vocabulary_terms

Numbered 0093 because 0092 is the current single head. The Part 5 tree named 0111,
but the rules say "use the next free migration number", and 0093-0110 are unused.

Same row-level-security shape as the other tenant tables (app/db/rls.py).
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0093_site_setup"
down_revision = "0092_vocabulary_terms"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "site_setup_drafts",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column(
            "tenant_id",
            sa.Uuid(),
            sa.ForeignKey("tenants.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("source_url", sa.String(length=2048), nullable=False),
        sa.Column("status", sa.String(length=16), nullable=False, server_default="queued"),
        sa.Column("facts", sa.JSON(), nullable=False, server_default=sa.text("'[]'::json")),
        sa.Column("pages_visited", sa.JSON(), nullable=False, server_default=sa.text("'[]'::json")),
        sa.Column("approved_facts", sa.JSON(), nullable=False, server_default=sa.text("'[]'::json")),
        sa.Column("error", sa.String(length=300), nullable=False, server_default=""),
        sa.Column("created_by_user_id", sa.Uuid(), nullable=True),
        sa.Column("approved_by_user_id", sa.Uuid(), nullable=True),
        sa.Column("approved_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("published_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index("ix_site_setup_drafts_tenant_id", "site_setup_drafts", ["tenant_id"])
    op.execute(sa.text("ALTER TABLE site_setup_drafts ENABLE ROW LEVEL SECURITY"))
    op.execute(sa.text("ALTER TABLE site_setup_drafts FORCE ROW LEVEL SECURITY"))
    op.execute(
        sa.text(
            "CREATE POLICY site_setup_drafts_tenant_isolation ON site_setup_drafts "
            "USING (tenant_id::text = current_setting('app.tenant_id', true)) "
            "WITH CHECK (tenant_id::text = current_setting('app.tenant_id', true))"
        )
    )


def downgrade() -> None:
    op.execute(sa.text("DROP POLICY IF EXISTS site_setup_drafts_tenant_isolation ON site_setup_drafts"))
    op.drop_index("ix_site_setup_drafts_tenant_id", table_name="site_setup_drafts")
    op.drop_table("site_setup_drafts")
