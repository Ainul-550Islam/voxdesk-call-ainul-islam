"""Owner call digest preferences (Part 5 / P21).

Revision ID: 0096_digest
Revises: 0095_spam_shield

Numbered 0096 because 0095 (P20) is the head. The Part 5 tree named 0114.
Same row-level-security shape as the other tenant tables (app/db/rls.py).
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0096_digest"
down_revision = "0095_spam_shield"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "digest_preferences",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("tenant_id", sa.Uuid(), sa.ForeignKey("tenants.id", ondelete="CASCADE"), nullable=False),
        sa.Column("user_id", sa.Uuid(), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
        sa.Column("channel", sa.String(length=16), nullable=False),
        sa.Column("destination", sa.String(length=320), nullable=False),
        sa.Column("enabled", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column("verified", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("verify_code_hash", sa.String(length=64), nullable=False, server_default=""),
        sa.Column("verify_expires_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("verify_attempts", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("verified_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index("ix_digest_preferences_tenant_id", "digest_preferences", ["tenant_id"])
    op.create_index("ix_digest_preferences_destination", "digest_preferences", ["destination"])
    op.execute(sa.text("ALTER TABLE digest_preferences ENABLE ROW LEVEL SECURITY"))
    op.execute(sa.text("ALTER TABLE digest_preferences FORCE ROW LEVEL SECURITY"))
    op.execute(
        sa.text(
            "CREATE POLICY digest_preferences_tenant_isolation ON digest_preferences "
            "USING (tenant_id::text = current_setting('app.tenant_id', true)) "
            "WITH CHECK (tenant_id::text = current_setting('app.tenant_id', true))"
        )
    )


def downgrade() -> None:
    op.execute(sa.text("DROP POLICY IF EXISTS digest_preferences_tenant_isolation ON digest_preferences"))
    op.drop_index("ix_digest_preferences_destination", table_name="digest_preferences")
    op.drop_index("ix_digest_preferences_tenant_id", table_name="digest_preferences")
    op.drop_table("digest_preferences")
