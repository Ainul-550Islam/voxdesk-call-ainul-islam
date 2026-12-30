"""Public call links: shareable web-call keys with their own limits.

Revision ID: 0092_call_links
Revises: 0091_call_debug_pcap_metadata
Create Date: 2026-12-29

A call link lets somebody who is not in the dashboard start a web call. The
secret is stored only as a SHA-256 hash (like ``public_widget_keys``), so the
row can verify a key and can never reproduce it. The link carries its own
``max_call_seconds`` and ``daily_call_cap`` because there is no operator on the
other end of a public link to enforce anything upstream, and the daily counter
is kept on the row so the cap check is one integer comparison rather than an
aggregate over call history on a public request path.
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0092_call_links"
down_revision = "0091_call_debug_pcap_metadata"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "call_links",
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
        sa.Column("agent_id", sa.String(length=120), nullable=False),
        sa.Column("label", sa.String(length=200), nullable=False, server_default=""),
        sa.Column("key_prefix", sa.String(length=40), nullable=False),
        sa.Column("key_hash", sa.String(length=128), nullable=False),
        sa.Column("status", sa.String(length=24), nullable=False, server_default="active"),
        sa.Column("max_call_seconds", sa.Integer(), nullable=False, server_default="300"),
        sa.Column("daily_call_cap", sa.Integer(), nullable=False, server_default="50"),
        sa.Column("daily_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("daily_count_date", sa.Date(), nullable=True),
        sa.Column("total_calls", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("allowed_origins", sa.JSON(), nullable=False, server_default="[]"),
        sa.Column(
            "created_by",
            sa.UUID(as_uuid=True),
            sa.ForeignKey("users.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column(
            "revoked_by",
            sa.UUID(as_uuid=True),
            sa.ForeignKey("users.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column("revoke_reason", sa.String(length=255), nullable=True),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("revoked_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_used_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_used_ip", sa.String(length=64), nullable=True),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
        sa.UniqueConstraint("key_hash", name="uq_call_links_key_hash"),
    )
    op.create_index("ix_call_links_tenant_id", "call_links", ["tenant_id"])
    op.create_index("ix_call_links_tenant_status", "call_links", ["tenant_id", "status"])
    op.create_index("ix_call_links_prefix", "call_links", ["key_prefix"])
    op.create_index("ix_call_links_agent", "call_links", ["tenant_id", "agent_id"])


def downgrade() -> None:
    op.drop_index("ix_call_links_agent", table_name="call_links")
    op.drop_index("ix_call_links_prefix", table_name="call_links")
    op.drop_index("ix_call_links_tenant_status", table_name="call_links")
    op.drop_index("ix_call_links_tenant_id", table_name="call_links")
    op.drop_table("call_links")
