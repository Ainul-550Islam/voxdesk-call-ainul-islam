"""WhatsApp Cloud calling: number bindings and the webhook event ledger.

Revision ID: 0093_whatsapp_calls
Revises: 0092_call_links
Create Date: 2026-12-29

Two tables, one idea each.

``whatsapp_call_bindings`` answers "whose call is this?" — a calling webhook
identifies the business only by Meta's *business phone number id*, so that id is
the lookup key and it is globally unique. Two tenants claiming one number would
be a routing bug that only shows up in production, so the database refuses it.

``whatsapp_call_events`` answers "have I already acted on this?" — Meta documents
no exactly-once delivery and no ordering guarantee for calling webhooks, so the
unique key ``(call_id, event, event_timestamp)`` is the whole idempotency story.
``event_timestamp`` is ``NOT NULL DEFAULT 0`` on purpose: in SQL two NULLs are not
equal, so a nullable column would let a duplicate with no timestamp insert twice.
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0093_whatsapp_calls"
down_revision = "0092_call_links"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "whatsapp_call_bindings",
        sa.Column("id", sa.UUID(as_uuid=True), primary_key=True, nullable=False),
        sa.Column(
            "tenant_id",
            sa.UUID(as_uuid=True),
            sa.ForeignKey("tenants.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "environment_id",
            sa.UUID(as_uuid=True),
            sa.ForeignKey("environments.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column("phone_number_id", sa.String(length=64), nullable=False),
        sa.Column("display_number", sa.String(length=32), nullable=False, server_default=""),
        sa.Column(
            "agent_id",
            sa.UUID(as_uuid=True),
            sa.ForeignKey("agents.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column("label", sa.String(length=120), nullable=False, server_default=""),
        sa.Column("enabled", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column(
            "created_by",
            sa.UUID(as_uuid=True),
            sa.ForeignKey("users.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
        sa.UniqueConstraint("phone_number_id", name="uq_whatsapp_call_bindings_number"),
    )
    op.create_index(
        "ix_whatsapp_call_bindings_tenant_id", "whatsapp_call_bindings", ["tenant_id"]
    )

    op.create_table(
        "whatsapp_call_events",
        sa.Column("id", sa.UUID(as_uuid=True), primary_key=True, nullable=False),
        sa.Column(
            "tenant_id",
            sa.UUID(as_uuid=True),
            sa.ForeignKey("tenants.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "binding_id",
            sa.UUID(as_uuid=True),
            sa.ForeignKey("whatsapp_call_bindings.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column("call_id", sa.String(length=128), nullable=False),
        sa.Column("event", sa.String(length=24), nullable=False),
        sa.Column("direction", sa.String(length=24), nullable=False, server_default=""),
        sa.Column(
            "event_timestamp", sa.BigInteger(), nullable=False, server_default="0"
        ),
        sa.Column("from_number", sa.String(length=32), nullable=False, server_default=""),
        sa.Column("to_number", sa.String(length=32), nullable=False, server_default=""),
        sa.Column("status", sa.String(length=32), nullable=False, server_default=""),
        sa.Column("duration_seconds", sa.BigInteger(), nullable=True),
        sa.Column("action", sa.String(length=24), nullable=False, server_default="none"),
        sa.Column("action_status", sa.String(length=48), nullable=False, server_default=""),
        sa.Column("payload", sa.JSON(), nullable=False, server_default="{}"),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
        sa.UniqueConstraint(
            "call_id", "event", "event_timestamp", name="uq_whatsapp_call_events_dedup"
        ),
    )
    op.create_index("ix_whatsapp_call_events_call_id", "whatsapp_call_events", ["call_id"])
    op.create_index(
        "ix_whatsapp_call_events_tenant_call", "whatsapp_call_events", ["tenant_id", "call_id"]
    )
    op.create_index(
        "ix_whatsapp_call_events_tenant_created",
        "whatsapp_call_events",
        ["tenant_id", "created_at"],
    )


def downgrade() -> None:
    op.drop_index(
        "ix_whatsapp_call_events_tenant_created", table_name="whatsapp_call_events"
    )
    op.drop_index("ix_whatsapp_call_events_tenant_call", table_name="whatsapp_call_events")
    op.drop_index("ix_whatsapp_call_events_call_id", table_name="whatsapp_call_events")
    op.drop_table("whatsapp_call_events")
    op.drop_index("ix_whatsapp_call_bindings_tenant_id", table_name="whatsapp_call_bindings")
    op.drop_table("whatsapp_call_bindings")
