"""Inbound caller blocks: one tenant's door policy, kept apart from DNC.

Revision ID: 0094_caller_blocks
Revises: 0093_whatsapp_calls
Create Date: 2026-12-29

One table, and three decisions inside it that a later reader will otherwise have
to reverse-engineer:

``UNIQUE (tenant_id, phone_e164)``
    Not ``(tenant_id, phone_e164, is_active)``. Re-blocking a number that was
    released has to *reactivate the same row*, because the earlier block is the
    history that answers "who let them back in, and when". A status column inside
    the key would instead accumulate one row per block/release cycle and make the
    unique constraint meaningless.

``released_at`` / ``released_by`` rather than ``DELETE``
    A released block is not a mistake to be erased; it is the record of a
    decision. Rows are soft-released, never deleted.

``expires_at`` nullable
    Most blocks are temporary. Expiry is evaluated at read time, so no scheduler
    has to run for a lapsed block to stop being enforced.

``phone_e164`` is the only phone column: the service normalises before insert, so
the same caller cannot occupy two rows in two formats.
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0094_caller_blocks"
down_revision = "0093_whatsapp_calls"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "caller_blocks",
        sa.Column("id", sa.UUID(as_uuid=True), primary_key=True, nullable=False),
        sa.Column(
            "tenant_id",
            sa.UUID(as_uuid=True),
            sa.ForeignKey("tenants.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("phone_e164", sa.String(length=32), nullable=False),
        sa.Column("reason", sa.String(length=255), nullable=False, server_default=""),
        sa.Column("source", sa.String(length=32), nullable=False, server_default="manual"),
        sa.Column(
            "created_by",
            sa.UUID(as_uuid=True),
            sa.ForeignKey("users.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("released_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "released_by",
            sa.UUID(as_uuid=True),
            sa.ForeignKey("users.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column("is_active", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.UniqueConstraint("tenant_id", "phone_e164", name="uq_caller_blocks_tenant_phone"),
    )
    op.create_index(
        "ix_caller_blocks_tenant_active", "caller_blocks", ["tenant_id", "is_active"]
    )
    op.create_index(
        "ix_caller_blocks_tenant_phone", "caller_blocks", ["tenant_id", "phone_e164"]
    )


def downgrade() -> None:
    op.drop_index("ix_caller_blocks_tenant_phone", table_name="caller_blocks")
    op.drop_index("ix_caller_blocks_tenant_active", table_name="caller_blocks")
    op.drop_table("caller_blocks")
