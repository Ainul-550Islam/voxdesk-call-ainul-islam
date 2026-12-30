"""bKash and Nagad as billing provider types.

Revision ID: 0097_bd_payment_providers
Revises: 0096_payment_links
Create Date: 2026-12-30

The `billing_provider_type` enum was created in 0008 with two labels, ``STRIPE`` and
``MANUAL``. SQLAlchemy stores an enum's **names**, not its values, so the labels to
add are ``BKASH`` and ``NAGAD`` — not ``bkash``/``nagad``. Getting that wrong on
PostgreSQL produces a value that no `BillingProviderType` member matches, which
surfaces as a 500 on the first subscription read rather than at migration time.

PostgreSQL needs ``ALTER TYPE ... ADD VALUE``; SQLite stores the column as a plain
VARCHAR and needs nothing. ``ADD VALUE`` cannot run inside a transaction block on
older PostgreSQL versions, so it is issued on the connection with autocommit rather
than through `op.execute` inside the migration's transaction.

Downgrade is intentionally a no-op: PostgreSQL cannot remove a value from an enum
type without recreating it and rewriting every dependent column, and pretending
otherwise in a `downgrade()` that nobody has ever run is worse than admitting it.
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0097_bd_payment_providers"
down_revision = "0096_payment_links"
branch_labels = None
depends_on = None

#: Labels as SQLAlchemy writes them: the enum member *names*.
NEW_LABELS = ("BKASH", "NAGAD")


def upgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name != "postgresql":
        # SQLite (the test suite) has no enum type to extend.
        return
    with bind.connect().execution_options(isolation_level="AUTOCOMMIT") as connection:
        for label in NEW_LABELS:
            connection.execute(
                sa.text(
                    "ALTER TYPE billingprovidertype ADD VALUE IF NOT EXISTS :label"
                ).bindparams(label=label)
            )


def downgrade() -> None:
    """Nothing to do — see the module docstring."""
    return
