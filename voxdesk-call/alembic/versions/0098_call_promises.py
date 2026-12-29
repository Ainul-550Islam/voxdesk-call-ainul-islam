"""Promise Ledger: the call_promises table (P2).

Revision ID: 0098_call_promises
Revises: 0097_knowledge_source_sync
Create Date: 2026-12-27

Why this migration exists
-------------------------
The agent already *said* "I will call you back tomorrow" -- nothing recorded it,
so nothing could keep it, breach it, or show it to the caller. ``call_promises``
is that record: one row per promise, with the sentence the caller heard, the
deadline it implied (when one is computable), and the status the ledger maintains.

Numbering note: the build plan called this ``0097_call_promises``. ``0097`` is
already ``0097_knowledge_source_sync`` (the P0 head), so this revision takes the
next free number and chains ``down_revision`` to it. Renaming a published
revision is how a migration history stops being replayable, so the plan bends to
the repository here -- and the change is reported rather than hidden.

RLS: ``call_promises`` is tenant data with a caller's own words in it, so it gets
the standard ``call_promises_tenant_isolation`` policy.

Audit enum: ``promise_status_changed`` is appended to ``auditaction``.
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0098_call_promises"
down_revision = "0097_knowledge_source_sync"
branch_labels = None
depends_on = None

RLS_TABLES = ("call_promises",)
# SQLAlchemy persists the AuditAction *member name*, so this label is the
# name, not the lower-case value. The value-case literal this line used to
# carry would be valid SQL and invisible on SQLite, and every PostgreSQL
# insert of a PROMISE_STATUS_CHANGED row would fail with
# "invalid input value for enum auditaction". Repaired here with the label
# the model actually writes (revision 0014 set the precedent for
# 0013's lower-case identity actions).
NEW_AUDIT_ACTIONS = ("PROMISE_STATUS_CHANGED",)
PROMISE_STATUSES = ("pending", "kept", "breached", "disputed", "cancelled")
PROMISE_CATEGORIES = ("callback", "refund", "quote", "availability", "follow_up", "other")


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
        "call_promises",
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
        sa.Column("promise_text", sa.Text(), nullable=False),
        sa.Column("quote", sa.Text(), nullable=False, server_default=""),
        sa.Column("category", sa.String(16), nullable=False, server_default="other"),
        sa.Column("status", sa.String(16), nullable=False, server_default="pending"),
        sa.Column("language", sa.String(8), nullable=False, server_default="en"),
        sa.Column("due_at", sa.DateTime(), nullable=True),
        sa.Column("confidence", sa.Float(), nullable=False, server_default="0"),
        sa.Column("turn_index", sa.Integer(), nullable=True),
        sa.Column("dedupe_key", sa.String(200), nullable=False),
        sa.Column(
            "detected_at", sa.DateTime(), nullable=False, server_default=sa.func.now()
        ),
        sa.Column("breached_at", sa.DateTime(), nullable=True),
        sa.Column("resolved_at", sa.DateTime(), nullable=True),
        sa.Column("resolution_note", sa.Text(), nullable=False, server_default=""),
        sa.Column("detail", sa.JSON(), nullable=False, server_default="{}"),
        sa.Column("created_at", sa.DateTime(), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(), nullable=False, server_default=sa.func.now()),
        sa.UniqueConstraint("tenant_id", "dedupe_key", name="uq_call_promise_dedupe"),
        sa.CheckConstraint(
            f"status IN {_in_list(PROMISE_STATUSES)}", name="ck_call_promise_status"
        ),
        sa.CheckConstraint(
            f"category IN {_in_list(PROMISE_CATEGORIES)}", name="ck_call_promise_category"
        ),
        sa.CheckConstraint("confidence >= 0 AND confidence <= 1", name="ck_call_promise_confidence"),
    )
    op.create_index("ix_call_promises_tenant_id", "call_promises", ["tenant_id"])
    op.create_index("ix_call_promises_call_id", "call_promises", ["call_id"])
    op.create_index("ix_call_promises_tenant_status", "call_promises", ["tenant_id", "status"])
    op.create_index("ix_call_promises_tenant_due", "call_promises", ["tenant_id", "due_at"])
    op.create_index("ix_call_promises_call", "call_promises", ["call_id", "status"])

    if bind.dialect.name == "postgresql":
        for table in RLS_TABLES:
            _enable_rls(table)


def downgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name == "postgresql":
        for table in RLS_TABLES:
            op.execute(sa.text(f"DROP POLICY IF EXISTS {table}_tenant_isolation ON {table}"))
            op.execute(sa.text(f"ALTER TABLE {table} DISABLE ROW LEVEL SECURITY"))
    op.drop_index("ix_call_promises_call", table_name="call_promises")
    op.drop_index("ix_call_promises_tenant_due", table_name="call_promises")
    op.drop_index("ix_call_promises_tenant_status", table_name="call_promises")
    op.drop_index("ix_call_promises_call_id", table_name="call_promises")
    op.drop_index("ix_call_promises_tenant_id", table_name="call_promises")
    op.drop_table("call_promises")
    # The audit enum member is intentionally NOT removed: PostgreSQL has no
    # DROP VALUE, and a historical audit row may already reference it.
