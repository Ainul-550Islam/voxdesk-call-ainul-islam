"""Caller Receipt + Truth Gate: call_receipts and receipt_corrections (P3).

Revision ID: 0099_call_receipts
Revises: 0098_call_promises
Create Date: 2026-12-27

Why this migration exists
-------------------------
The caller had no artefact they could keep: the promise lived in our database and
the receipt in an email nobody sent. ``call_receipts`` holds the published
document and the **hash** of the signed public link -- the token itself is never
stored, so a database read cannot reconstruct a working URL and revoking one is a
single column update. ``receipt_corrections`` is the caller's right to disagree:
one row per corrected field, resolved by a person, and an accepted correction
mints the regression case that pins the fix.

RLS: both tables are tenant data (the receipt quotes the caller's own words), so
both get the standard ``<table>_tenant_isolation`` policy.

Audit enum: the receipt lifecycle members are appended to ``auditaction``.
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0099_call_receipts"
down_revision = "0098_call_promises"
branch_labels = None
depends_on = None

RLS_TABLES = ("call_receipts", "receipt_corrections")
# Member names, not values — see the note in 0098_call_promises.py.
NEW_AUDIT_ACTIONS = (
    "RECEIPT_DRAFTED",
    "RECEIPT_PUBLISHED",
    "RECEIPT_BLOCKED",
    "RECEIPT_OVERRIDE",
    "RECEIPT_REVOKED",
    "RECEIPT_CONFIRMED",
    "RECEIPT_CORRECTION_RESOLVED",
)
RECEIPT_STATUSES = ("draft", "published", "blocked", "revoked")
GATE_STATUSES = ("pending", "passed", "blocked")
CORRECTION_STATUSES = ("open", "accepted", "rejected", "disputed")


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
        "call_receipts",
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
            nullable=False,
        ),
        sa.Column("status", sa.String(16), nullable=False, server_default="draft"),
        #: sha256(token) hex. The token is returned once and never persisted.
        sa.Column("token_hash", sa.String(64), nullable=True, unique=True),
        sa.Column("token_expires_at", sa.DateTime(), nullable=True),
        sa.Column("payload", sa.JSON(), nullable=False, server_default="{}"),
        sa.Column(
            "truth_gate_status", sa.String(16), nullable=False, server_default="pending"
        ),
        sa.Column("gate_blockers", sa.JSON(), nullable=False, server_default="[]"),
        sa.Column("published_at", sa.DateTime(), nullable=True),
        sa.Column("revoked_at", sa.DateTime(), nullable=True),
        sa.Column("override_by", sa.String(120), nullable=True),
        sa.Column("override_reason", sa.Text(), nullable=False, server_default=""),
        sa.Column("created_at", sa.DateTime(), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(), nullable=False, server_default=sa.func.now()),
        sa.UniqueConstraint("tenant_id", "call_id", name="uq_call_receipt_call"),
        sa.CheckConstraint(
            f"status IN {_in_list(RECEIPT_STATUSES)}", name="ck_call_receipt_status"
        ),
        sa.CheckConstraint(
            f"truth_gate_status IN {_in_list(GATE_STATUSES)}", name="ck_call_receipt_gate"
        ),
    )
    op.create_index("ix_call_receipts_tenant_id", "call_receipts", ["tenant_id"])
    op.create_index("ix_call_receipts_call_id", "call_receipts", ["call_id"])
    op.create_index("ix_call_receipts_tenant_status", "call_receipts", ["tenant_id", "status"])
    op.create_index(
        "ix_call_receipts_tenant_published", "call_receipts", ["tenant_id", "published_at"]
    )

    op.create_table(
        "receipt_corrections",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column(
            "tenant_id",
            sa.Uuid(),
            sa.ForeignKey("tenants.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "receipt_id",
            sa.Uuid(),
            sa.ForeignKey("call_receipts.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("field", sa.String(40), nullable=False),
        sa.Column("previous_value", sa.Text(), nullable=False, server_default=""),
        sa.Column("corrected_value", sa.Text(), nullable=False, server_default=""),
        sa.Column("reason", sa.Text(), nullable=False, server_default=""),
        sa.Column("status", sa.String(16), nullable=False, server_default="open"),
        sa.Column("reporter", sa.String(120), nullable=False, server_default=""),
        sa.Column("regression_test", sa.String(240), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False, server_default=sa.func.now()),
        sa.Column("resolved_at", sa.DateTime(), nullable=True),
        sa.CheckConstraint(
            f"status IN {_in_list(CORRECTION_STATUSES)}", name="ck_receipt_correction_status"
        ),
    )
    op.create_index("ix_receipt_corrections_tenant_id", "receipt_corrections", ["tenant_id"])
    op.create_index("ix_receipt_corrections_receipt_id", "receipt_corrections", ["receipt_id"])
    op.create_index(
        "ix_receipt_corrections_tenant_status", "receipt_corrections", ["tenant_id", "status"]
    )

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
        "ix_receipt_corrections_tenant_status",
        "ix_receipt_corrections_receipt_id",
        "ix_receipt_corrections_tenant_id",
    ):
        op.drop_index(index, table_name="receipt_corrections")
    op.drop_table("receipt_corrections")
    for index in (
        "ix_call_receipts_tenant_published",
        "ix_call_receipts_tenant_status",
        "ix_call_receipts_call_id",
        "ix_call_receipts_tenant_id",
    ):
        op.drop_index(index, table_name="call_receipts")
    op.drop_table("call_receipts")
