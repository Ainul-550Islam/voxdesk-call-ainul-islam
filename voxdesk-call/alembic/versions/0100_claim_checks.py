"""Truth Guard: the claim_checks table (P4).

Revision ID: 0100_claim_checks
Revises: 0099_call_receipts
Create Date: 2026-12-27

Why this migration exists
-------------------------
The guard's value is not the block, it is the record: how often a sentence was
withheld, why, how long the check took, and -- for speech-to-speech calls we
cannot intercept -- that a claim went out and was found afterwards. Without a row
per verdict, "we block unsupported prices" is a claim about our own code that
nobody can audit.

``mode`` separates the two paths so a post-hoc finding is never counted as a
block: ``realtime`` rows can have ``blocked = true``, ``posthoc`` rows are always
findings about audio the caller already heard.

RLS: the sentences are customer speech, so the table is tenant-scoped with the
standard policy.

Audit enum: ``claim_blocked`` and ``publish_blocked_by_truth_gate``.
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0100_claim_checks"
down_revision = "0099_call_receipts"
branch_labels = None
depends_on = None

RLS_TABLES = ("claim_checks",)
# Member names, not values — see the note in 0098_call_promises.py.
NEW_AUDIT_ACTIONS = ("CLAIM_BLOCKED", "PUBLISH_BLOCKED_BY_TRUTH_GATE")
VERDICTS = ("supported", "unsupported")
MODES = ("realtime", "posthoc")


def _enable_rls(table: str) -> None:
    op.execute(
        sa.text(
            f"""
            DO $$
            BEGIN
                ALTER TABLE {table} ENABLE ROW LEVEL SECURITY;
                ALTER TABLE {table} FORCE ROW LEVEL SECURITY;
                IF NOT EXISTS (
                    SELECT 1 FROM pg_policies
                    WHERE tablename = '{table}' AND policyname = '{table}_tenant_isolation'
                ) THEN
                    CREATE POLICY {table}_tenant_isolation ON {table}
                        USING (tenant_id = current_setting('app.tenant_id', true)::uuid)
                        WITH CHECK (tenant_id = current_setting('app.tenant_id', true)::uuid);
                END IF;
            END
            $$
            """
        )
    )


def _in_list(values: tuple[str, ...]) -> str:
    return "(" + ",".join(f"'{value}'" for value in values) + ")"


def upgrade() -> None:
    bind = op.get_bind()

    if bind.dialect.name == "postgresql":
        with op.get_context().autocommit_block():
            for value in NEW_AUDIT_ACTIONS:
                op.execute(f"ALTER TYPE auditaction ADD VALUE IF NOT EXISTS '{value}'")

    op.create_table(
        "claim_checks",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column(
            "tenant_id",
            sa.Uuid(),
            sa.ForeignKey("tenants.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "call_id",
            sa.Uuid(),
            sa.ForeignKey("calls.id", ondelete="CASCADE"),
            nullable=True,
        ),
        sa.Column("mode", sa.String(12), nullable=False, server_default="realtime"),
        sa.Column("sentence", sa.Text(), nullable=False),
        sa.Column("verdict", sa.String(16), nullable=False),
        sa.Column("reasons", sa.JSON(), nullable=False, server_default="[]"),
        sa.Column("latency_ms", sa.Float(), nullable=False, server_default="0"),
        sa.Column("blocked", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("created_at", sa.DateTime(), nullable=False, server_default=sa.func.now()),
        sa.CheckConstraint(f"verdict IN {_in_list(VERDICTS)}", name="ck_claim_check_verdict"),
        sa.CheckConstraint(f"mode IN {_in_list(MODES)}", name="ck_claim_check_mode"),
        sa.CheckConstraint("latency_ms >= 0", name="ck_claim_check_latency"),
    )
    op.create_index("ix_claim_checks_tenant_id", "claim_checks", ["tenant_id"])
    op.create_index("ix_claim_checks_call_id", "claim_checks", ["call_id"])
    op.create_index("ix_claim_checks_tenant_created", "claim_checks", ["tenant_id", "created_at"])
    op.create_index("ix_claim_checks_call_mode", "claim_checks", ["call_id", "mode"])

    if bind.dialect.name == "postgresql":
        for table in RLS_TABLES:
            _enable_rls(table)


def downgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name == "postgresql":
        for table in RLS_TABLES:
            op.execute(sa.text(f"DROP POLICY IF EXISTS {table}_tenant_isolation ON {table}"))
            op.execute(sa.text(f"ALTER TABLE {table} DISABLE ROW LEVEL SECURITY"))
    for index in (
        "ix_claim_checks_call_mode",
        "ix_claim_checks_tenant_created",
        "ix_claim_checks_call_id",
        "ix_claim_checks_tenant_id",
    ):
        op.drop_index(index, table_name="claim_checks")
    op.drop_table("claim_checks")
