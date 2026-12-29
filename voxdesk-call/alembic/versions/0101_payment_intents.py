"""bKash payment links: the payment_intents table (P5).

Revision ID: 0101_payment_intents
Revises: 0100_claim_checks
Create Date: 2026-12-27

Why this migration exists (and why it is a fourth revision)
-----------------------------------------------------------
The build plan listed three migrations (promises, receipts, claim checks) and
described P5's payment link without a table. Sending a link and then marking it
"paid" from a browser redirect is exactly the failure this project exists to
avoid, so the paid state needs durable, provider-verified backing: a row that
records what was asked for, what the provider said, and when we asked.

This is the deviation: a fourth revision, reported rather than hidden. P5 cannot
be honest without it.

Nothing credential-shaped lives here. There is no PIN column, no OTP column and
no card column, because those are typed on bKash's page and never reach us.

``paid`` is written by one function (``app.trust.payments.handle_callback``) after
bKash's own query answers ``Completed`` with a transaction id and a matching
amount; the unique invoice and idempotency keys make a repeated callback a no-op
rather than a second booking.

RLS: tenant-scoped like every other table here.

Audit enum: ``payment_link_created``, ``payment_confirmed`` and
``payment_verification_failed``.
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0101_payment_intents"
down_revision = "0100_claim_checks"
branch_labels = None
depends_on = None

RLS_TABLES = ("payment_intents",)
# Member names, not values — see the note in 0098_call_promises.py.
NEW_AUDIT_ACTIONS = (
    "PAYMENT_LINK_CREATED",
    "PAYMENT_CONFIRMED",
    "PAYMENT_VERIFICATION_FAILED",
)
PAYMENT_STATUSES = ("created", "link_sent", "paid", "failed", "expired")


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
        "payment_intents",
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
        sa.Column(
            "promise_id",
            sa.Uuid(),
            sa.ForeignKey("call_promises.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column("provider", sa.String(24), nullable=False, server_default="bkash"),
        sa.Column("amount_bdt", sa.Numeric(12, 2), nullable=False),
        sa.Column("currency", sa.String(3), nullable=False, server_default="BDT"),
        sa.Column("invoice_number", sa.String(64), nullable=False),
        sa.Column("idempotency_key", sa.String(200), nullable=False),
        sa.Column("status", sa.String(16), nullable=False, server_default="created"),
        sa.Column("provider_payment_id", sa.String(64), nullable=True),
        sa.Column("provider_trx_id", sa.String(64), nullable=True),
        sa.Column("checkout_url", sa.Text(), nullable=False, server_default=""),
        sa.Column("payer_msisdn", sa.String(32), nullable=False, server_default=""),
        sa.Column("expires_at", sa.DateTime(), nullable=True),
        sa.Column("paid_at", sa.DateTime(), nullable=True),
        sa.Column("last_verified_at", sa.DateTime(), nullable=True),
        sa.Column("provider_state", sa.JSON(), nullable=False, server_default="{}"),
        sa.Column("created_at", sa.DateTime(), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(), nullable=False, server_default=sa.func.now()),
        sa.UniqueConstraint("tenant_id", "invoice_number", name="uq_payment_intent_invoice"),
        sa.UniqueConstraint("tenant_id", "idempotency_key", name="uq_payment_intent_idem"),
        sa.CheckConstraint(
            f"status IN {_in_list(PAYMENT_STATUSES)}", name="ck_payment_intent_status"
        ),
        sa.CheckConstraint("amount_bdt > 0", name="ck_payment_intent_amount"),
        sa.CheckConstraint("currency = 'BDT'", name="ck_payment_intent_currency"),
    )
    op.create_index("ix_payment_intents_tenant_id", "payment_intents", ["tenant_id"])
    op.create_index("ix_payment_intents_call_id", "payment_intents", ["call_id"])
    op.create_index("ix_payment_intents_tenant_status", "payment_intents", ["tenant_id", "status"])
    op.create_index("ix_payment_intents_tenant_created", "payment_intents", ["tenant_id", "created_at"])
    op.create_index("ix_payment_intents_provider_payment", "payment_intents", ["provider_payment_id"])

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
        "ix_payment_intents_provider_payment",
        "ix_payment_intents_tenant_created",
        "ix_payment_intents_tenant_status",
        "ix_payment_intents_call_id",
        "ix_payment_intents_tenant_id",
    ):
        op.drop_index(index, table_name="payment_intents")
    op.drop_table("payment_intents")
