"""Daily reports: one closed-day statement per tenant per local day.

Revision ID: 0095_daily_reports
Revises: 0094_caller_blocks
Create Date: 2026-12-29

Four decisions worth recording, because each one is a bug waiting to happen:

``UNIQUE (tenant_id, report_date)``
    The idempotency guarantee for the whole feature. A retried job, a manual run
    and a double tick all converge on one row, so "yesterday's report" cannot
    exist twice with different figures.

``report_date`` is a ``DATE``, not a timestamp
    It is the tenant's *local calendar day*. Storing an instant would force every
    reader to re-derive the day from a timezone, and the day a report describes
    must not depend on who is reading it.

``window_start`` / ``window_end`` are stored alongside it
    The UTC instants that local day covered, frozen at generation time. Without
    them a tenant that changes timezone silently reinterprets every historical
    report.

``cost_millicents`` is nullable
    NULL means "not priced"; 0 means "priced, and free". Collapsing the two would
    print a confident zero for usage the price book has no rate for.
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0095_daily_reports"
down_revision = "0094_caller_blocks"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "daily_reports",
        sa.Column("id", sa.UUID(as_uuid=True), primary_key=True, nullable=False),
        sa.Column(
            "tenant_id",
            sa.UUID(as_uuid=True),
            sa.ForeignKey("tenants.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("report_date", sa.Date(), nullable=False),
        sa.Column("timezone_name", sa.String(length=64), nullable=False, server_default="UTC"),
        sa.Column("window_start", sa.DateTime(timezone=True), nullable=False),
        sa.Column("window_end", sa.DateTime(timezone=True), nullable=False),
        sa.Column("calls_total", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("calls_answered", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("calls_missed", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("calls_failed", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("calls_transferred", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("calls_inbound", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("calls_outbound", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("call_seconds_total", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("unique_callers", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("leads_created", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("bookings_created", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("bookings_cancelled", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("appointments_scheduled", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("cost_millicents", sa.Integer(), nullable=True),
        sa.Column("charge_millicents", sa.Integer(), nullable=True),
        sa.Column("cost_currency", sa.String(length=8), nullable=False, server_default="USD"),
        sa.Column(
            "price_book_version", sa.String(length=32), nullable=False, server_default=""
        ),
        sa.Column("unpriced_components", sa.JSON(), nullable=False, server_default="[]"),
        sa.Column("usage_quantities", sa.JSON(), nullable=False, server_default="{}"),
        sa.Column("summary_text", sa.Text(), nullable=False, server_default=""),
        sa.Column(
            "generated_source", sa.String(length=16), nullable=False, server_default="manual"
        ),
        sa.Column(
            "generated_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.Column("generation_count", sa.Integer(), nullable=False, server_default="1"),
        sa.Column(
            "delivery_state",
            sa.String(length=24),
            nullable=False,
            server_default="not_published",
        ),
        sa.Column("outbox_event_id", sa.UUID(as_uuid=True), nullable=True),
        sa.Column("delivery_note", sa.String(length=255), nullable=False, server_default=""),
        sa.UniqueConstraint("tenant_id", "report_date", name="uq_daily_reports_tenant_date"),
    )
    op.create_index(
        "ix_daily_reports_tenant_date", "daily_reports", ["tenant_id", "report_date"]
    )


def downgrade() -> None:
    op.drop_index("ix_daily_reports_tenant_date", table_name="daily_reports")
    op.drop_table("daily_reports")
