"""Stage nullable lead E.164 column without changing DNC behavior.

Revision ID: 0096_lead_phone_e164
Revises: 0092_postgres_model_alignment

This is deliberately only the schema phase of PART 22. The current DNC scans
must remain enabled. No data backfill, concurrent index, policy migration,
readiness flag or indexed-only cutover is performed here. Before upgrade,
review table locks, privilege/RLS behavior, backup and rolling-deploy order.
Downgrade drops the column and all values it contains.
"""
from __future__ import annotations

from alembic import op
import sqlalchemy as sa

revision = "0096_lead_phone_e164"
down_revision = "0092_postgres_model_alignment"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("leads", sa.Column("phone_e164", sa.String(length=32), nullable=True))


def downgrade() -> None:
    op.drop_column("leads", "phone_e164")
