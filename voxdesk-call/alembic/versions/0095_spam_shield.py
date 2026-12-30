"""Spam shield: caller allow/block entries and screening events (Part 5 / P20).

Revision ID: 0095_spam_shield
Revises: 0094_selftest

Numbered 0095 because 0094 (P19) is the head. The Part 5 tree named 0113.
Same row-level-security shape as the other tenant tables (app/db/rls.py).
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0095_spam_shield"
down_revision = "0094_selftest"
branch_labels = None
depends_on = None

_TABLES = ("blocked_callers", "spam_events")


def _enable_rls(table: str) -> None:
    op.execute(sa.text(f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY"))
    op.execute(sa.text(f"ALTER TABLE {table} FORCE ROW LEVEL SECURITY"))
    op.execute(
        sa.text(
            f"CREATE POLICY {table}_tenant_isolation ON {table} "
            "USING (tenant_id::text = current_setting('app.tenant_id', true)) "
            "WITH CHECK (tenant_id::text = current_setting('app.tenant_id', true))"
        )
    )


def upgrade() -> None:
    op.create_table(
        "blocked_callers",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("tenant_id", sa.Uuid(), sa.ForeignKey("tenants.id", ondelete="CASCADE"), nullable=False),
        sa.Column("phone_e164", sa.String(length=32), nullable=False),
        sa.Column("list_kind", sa.String(length=8), nullable=False),
        sa.Column("reason", sa.String(length=120), nullable=False, server_default=""),
        sa.Column("source", sa.String(length=16), nullable=False, server_default="manual"),
        sa.Column("created_by_user_id", sa.Uuid(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("removed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("removed_by_user_id", sa.Uuid(), nullable=True),
    )
    op.create_index("ix_blocked_callers_tenant_id", "blocked_callers", ["tenant_id"])
    op.create_index("ix_blocked_callers_tenant_phone", "blocked_callers", ["tenant_id", "phone_e164"])

    op.create_table(
        "spam_events",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("tenant_id", sa.Uuid(), sa.ForeignKey("tenants.id", ondelete="CASCADE"), nullable=False),
        sa.Column("call_sid", sa.String(length=64), nullable=False),
        sa.Column("from_number", sa.String(length=32), nullable=False),
        sa.Column("to_number", sa.String(length=32), nullable=False),
        sa.Column("decision", sa.String(length=16), nullable=False),
        sa.Column("rule", sa.String(length=64), nullable=False),
        sa.Column("detail", sa.String(length=300), nullable=False, server_default=""),
        sa.Column("reversed", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("reversed_by_user_id", sa.Uuid(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index("ix_spam_events_tenant_id", "spam_events", ["tenant_id"])
    op.create_index("ix_spam_events_call_sid", "spam_events", ["call_sid"])

    for table in _TABLES:
        _enable_rls(table)


def downgrade() -> None:
    for table in reversed(_TABLES):
        op.execute(sa.text(f"DROP POLICY IF EXISTS {table}_tenant_isolation ON {table}"))
    op.drop_index("ix_spam_events_call_sid", table_name="spam_events")
    op.drop_index("ix_spam_events_tenant_id", table_name="spam_events")
    op.drop_table("spam_events")
    op.drop_index("ix_blocked_callers_tenant_phone", table_name="blocked_callers")
    op.drop_index("ix_blocked_callers_tenant_id", table_name="blocked_callers")
    op.drop_table("blocked_callers")
