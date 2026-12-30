"""Payment links: the tenant's price list, and every link the agent sent.

Revision ID: 0096_payment_links
Revises: 0095_daily_reports
Create Date: 2026-12-29

Three decisions worth recording, because each one is a way to charge a stranger
the wrong amount:

``payment_options.amount_minor`` is an ``INTEGER`` in minor units
    Money never touches a float here. Every rounding decision is the tenant's,
    made once on a dashboard form, and the integer that leaves is the integer the
    provider is asked for.

``UNIQUE (tenant_id, key)``
    The voice tool matches an option by exact key. A second row with the same key
    would make "which price did the caller hear?" depend on row order.

``payment_links`` is a ledger, not a payment record
    It says a link was created and texted. Nothing in this feature writes ``paid``,
    and there is deliberately no ``paid_at`` column: only a verified provider event
    may claim money arrived, and inventing that column here would invite a future
    endpoint to set it.

The CHECK on ``amount_minor <= 100000000`` is a fat-finger guard, not a business
rule: a dashboard typo that adds a zero would otherwise be read out loud, by a
voice agent, to a live caller.
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0096_payment_links"
down_revision = "0095_daily_reports"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "payment_options",
        sa.Column("id", sa.UUID(as_uuid=True), primary_key=True, nullable=False),
        sa.Column(
            "tenant_id",
            sa.UUID(as_uuid=True),
            sa.ForeignKey("tenants.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("key", sa.String(length=48), nullable=False),
        sa.Column("label", sa.String(length=120), nullable=False),
        sa.Column("description", sa.Text(), nullable=False, server_default=""),
        sa.Column("amount_minor", sa.Integer(), nullable=False),
        sa.Column("currency", sa.String(length=3), nullable=False, server_default="USD"),
        sa.Column("active", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
        sa.UniqueConstraint("tenant_id", "key", name="uq_payment_options_tenant_key"),
        sa.CheckConstraint("amount_minor > 0", name="ck_payment_options_amount_positive"),
        sa.CheckConstraint(
            "amount_minor <= 100000000", name="ck_payment_options_amount_ceiling"
        ),
        sa.CheckConstraint("length(currency) = 3", name="ck_payment_options_currency_length"),
    )
    op.create_index("ix_payment_options_tenant_id", "payment_options", ["tenant_id"])

    op.create_table(
        "payment_links",
        sa.Column("id", sa.UUID(as_uuid=True), primary_key=True, nullable=False),
        sa.Column(
            "tenant_id",
            sa.UUID(as_uuid=True),
            sa.ForeignKey("tenants.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "call_id",
            sa.UUID(as_uuid=True),
            sa.ForeignKey("calls.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column(
            "option_id",
            sa.UUID(as_uuid=True),
            sa.ForeignKey("payment_options.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column("option_key", sa.String(length=48), nullable=False),
        sa.Column("label", sa.String(length=120), nullable=False, server_default=""),
        sa.Column("amount_minor", sa.Integer(), nullable=False),
        sa.Column("currency", sa.String(length=3), nullable=False),
        sa.Column("provider", sa.String(length=24), nullable=False, server_default=""),
        sa.Column("external_id", sa.String(length=120), nullable=False, server_default=""),
        sa.Column("url", sa.String(length=512), nullable=False, server_default=""),
        sa.Column("status", sa.String(length=16), nullable=False),
        sa.Column("idempotency_key", sa.String(length=160), nullable=False),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
        sa.Column("sent_at", sa.DateTime(timezone=True), nullable=True),
        sa.UniqueConstraint("tenant_id", "idempotency_key", name="uq_payment_links_idempotency"),
        sa.CheckConstraint("amount_minor > 0", name="ck_payment_links_amount_positive"),
        sa.CheckConstraint(
            "status IN ('sent', 'send_failed', 'failed')", name="ck_payment_links_status"
        ),
    )
    op.create_index("ix_payment_links_tenant_id", "payment_links", ["tenant_id"])
    op.create_index("ix_payment_links_call_id", "payment_links", ["call_id"])


def downgrade() -> None:
    op.drop_index("ix_payment_links_call_id", table_name="payment_links")
    op.drop_index("ix_payment_links_tenant_id", table_name="payment_links")
    op.drop_table("payment_links")
    op.drop_index("ix_payment_options_tenant_id", table_name="payment_options")
    op.drop_table("payment_options")
