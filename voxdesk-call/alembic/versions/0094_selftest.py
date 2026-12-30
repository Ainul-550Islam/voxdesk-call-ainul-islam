"""Website-agent self-test runs and their per-question results (Part 5 / P19).

Revision ID: 0094_selftest
Revises: 0093_site_setup

Numbered 0094 because 0093 (P18) is the current head. The Part 5 tree named 0112.
Same row-level-security shape as the other tenant tables (app/db/rls.py).
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0094_selftest"
down_revision = "0093_site_setup"
branch_labels = None
depends_on = None

_TABLES = ("selftest_runs", "selftest_items")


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
        "selftest_runs",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("tenant_id", sa.Uuid(), sa.ForeignKey("tenants.id", ondelete="CASCADE"), nullable=False),
        sa.Column(
            "draft_id",
            sa.Uuid(),
            sa.ForeignKey("site_setup_drafts.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("agent_id", sa.String(length=128), nullable=False),
        sa.Column("agent_version_number", sa.Integer(), nullable=False),
        sa.Column("status", sa.String(length=16), nullable=False, server_default="queued"),
        sa.Column("total", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("passed", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("error", sa.String(length=300), nullable=False, server_default=""),
        sa.Column("created_by_user_id", sa.Uuid(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.create_index("ix_selftest_runs_tenant_id", "selftest_runs", ["tenant_id"])
    op.create_index("ix_selftest_runs_draft_id", "selftest_runs", ["draft_id"])

    op.create_table(
        "selftest_items",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("tenant_id", sa.Uuid(), sa.ForeignKey("tenants.id", ondelete="CASCADE"), nullable=False),
        sa.Column("run_id", sa.Uuid(), sa.ForeignKey("selftest_runs.id", ondelete="CASCADE"), nullable=False),
        sa.Column("fact_index", sa.Integer(), nullable=False),
        sa.Column("question", sa.String(length=300), nullable=False),
        sa.Column("expected", sa.String(length=300), nullable=False),
        sa.Column("source_url", sa.String(length=2048), nullable=False),
        sa.Column("reply", sa.String(length=1000), nullable=False, server_default=""),
        sa.Column("passed", sa.Boolean(), nullable=False),
        sa.Column("reason", sa.String(length=120), nullable=False, server_default=""),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index("ix_selftest_items_tenant_id", "selftest_items", ["tenant_id"])
    op.create_index("ix_selftest_items_run_id", "selftest_items", ["run_id"])

    for table in _TABLES:
        _enable_rls(table)


def downgrade() -> None:
    for table in reversed(_TABLES):
        op.execute(sa.text(f"DROP POLICY IF EXISTS {table}_tenant_isolation ON {table}"))
    op.drop_index("ix_selftest_items_run_id", table_name="selftest_items")
    op.drop_index("ix_selftest_items_tenant_id", table_name="selftest_items")
    op.drop_table("selftest_items")
    op.drop_index("ix_selftest_runs_draft_id", table_name="selftest_runs")
    op.drop_index("ix_selftest_runs_tenant_id", table_name="selftest_runs")
    op.drop_table("selftest_runs")
