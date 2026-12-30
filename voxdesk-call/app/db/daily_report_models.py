# File: app/db/daily_report_models.py — F10: one row per tenant per local day
"""``daily_reports``: the numbers a business is sent at the end of its day.

Why a table and not an on-the-fly aggregation
---------------------------------------------
A report is a *statement about a closed day*. Once a day is over its figures must
stop moving: a call that gets its transcript an hour later, a booking that is
cancelled the next morning, a provider usage row that lands late — none of them
may silently rewrite yesterday's number after somebody has read it. So the
figures are computed once and stored, and the row says which day, which timezone
and which price book produced them.

``report_date`` is the tenant's **local** calendar day, and ``window_start`` /
``window_end`` are the UTC instants that day covered for that tenant. Both are
stored because neither is derivable from the other after the fact: a tenant that
moves from `Asia/Dhaka` to `Europe/London` would otherwise reinterpret every
report it has ever produced.

``UNIQUE (tenant_id, report_date)`` is the idempotency guarantee: a retried job, a
manual re-run and a double-scheduled tick all converge on one row, so "yesterday's
report" can never be sent twice with different figures.

Delivery state is recorded, never assumed
-----------------------------------------
``delivery_state`` starts as ``not_published`` and becomes ``queued`` when the
report is published to the transactional outbox, carrying the event id. This
table does **not** claim a webhook was reached — the outbox dispatcher owns that,
and duplicating its verdict here would be a second source of truth that drifts.
"""

from __future__ import annotations

import uuid
from datetime import date, datetime, timezone

from sqlalchemy import (
    Date,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    JSON,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy import Uuid as UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.db.models import Base

#: The row has not been handed to the outbox yet (or publishing failed).
DELIVERY_NOT_PUBLISHED = "not_published"
#: The outbox owns the event from here on: it will retry, and it decides.
DELIVERY_QUEUED = "queued"


def _uuid() -> uuid.UUID:
    return uuid.uuid4()


def _now() -> datetime:
    return datetime.now(timezone.utc)


class DailyReport(Base):
    """The closed-day figures for one tenant."""

    __tablename__ = "daily_reports"
    __table_args__ = (
        UniqueConstraint("tenant_id", "report_date", name="uq_daily_reports_tenant_date"),
        Index("ix_daily_reports_tenant_date", "tenant_id", "report_date"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=_uuid)
    tenant_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("tenants.id", ondelete="CASCADE"), nullable=False
    )

    #: The tenant's local calendar day this report describes.
    report_date: Mapped[date] = mapped_column(Date, nullable=False)
    #: The IANA zone the day was measured in, captured at generation time.
    timezone_name: Mapped[str] = mapped_column(String(64), default="UTC", nullable=False)
    window_start: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    window_end: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)

    # ---- calls -----------------------------------------------------------
    calls_total: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    calls_answered: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    calls_missed: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    calls_failed: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    calls_transferred: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    calls_inbound: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    calls_outbound: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    #: Whole seconds of talk time. An integer for the same reason ``UsageEvent``
    #: stores seconds: summing floats until the total stops matching is a bug
    #: that only shows up in a month-end number nobody can explain.
    call_seconds_total: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    #: A count, never the numbers themselves — a report is not a call log.
    unique_callers: Mapped[int] = mapped_column(Integer, default=0, nullable=False)

    # ---- leads and bookings ----------------------------------------------
    leads_created: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    bookings_created: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    bookings_cancelled: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    appointments_scheduled: Mapped[int] = mapped_column(Integer, default=0, nullable=False)

    # ---- cost -------------------------------------------------------------
    #: Provider cost in millicents (1/100,000 of a currency unit), or NULL when
    #: nothing could be priced. NULL and 0 mean different things: 0 is "priced,
    #: and it was free", NULL is "we do not know".
    cost_millicents: Mapped[int | None] = mapped_column(Integer, nullable=True)
    charge_millicents: Mapped[int | None] = mapped_column(Integer, nullable=True)
    cost_currency: Mapped[str] = mapped_column(String(8), default="USD", nullable=False)
    price_book_version: Mapped[str] = mapped_column(String(32), default="", nullable=False)
    #: Components the price book had no rate for. Named so a report that
    #: under-counts says which part it could not price.
    unpriced_components: Mapped[list] = mapped_column(JSON, default=list, nullable=False)
    #: metric -> quantity in the metric's smallest unit.
    usage_quantities: Mapped[dict] = mapped_column(JSON, default=dict, nullable=False)

    # ---- provenance and delivery -----------------------------------------
    summary_text: Mapped[str] = mapped_column(Text, default="", nullable=False)
    #: ``scheduled`` (a durable job) or ``manual`` (an operator asked for it).
    generated_source: Mapped[str] = mapped_column(String(16), default="manual", nullable=False)
    generated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=_now, nullable=False
    )
    #: How many times the figures were recomputed. 1 for a first generation.
    generation_count: Mapped[int] = mapped_column(Integer, default=1, nullable=False)

    delivery_state: Mapped[str] = mapped_column(
        String(24), default=DELIVERY_NOT_PUBLISHED, nullable=False
    )
    outbox_event_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), nullable=True)
    delivery_note: Mapped[str] = mapped_column(String(255), default="", nullable=False)

    def as_dict(self) -> dict:
        return {
            "id": str(self.id),
            "tenant_id": str(self.tenant_id),
            "report_date": self.report_date.isoformat(),
            "timezone": self.timezone_name,
            "window_start": self.window_start.isoformat() if self.window_start else None,
            "window_end": self.window_end.isoformat() if self.window_end else None,
            "calls": {
                "total": self.calls_total,
                "answered": self.calls_answered,
                "missed": self.calls_missed,
                "failed": self.calls_failed,
                "transferred": self.calls_transferred,
                "inbound": self.calls_inbound,
                "outbound": self.calls_outbound,
                "seconds_total": self.call_seconds_total,
                "unique_callers": self.unique_callers,
            },
            "leads": {"created": self.leads_created},
            "bookings": {
                "created": self.bookings_created,
                "cancelled": self.bookings_cancelled,
                "scheduled_for_the_day": self.appointments_scheduled,
            },
            "cost": {
                "millicents": self.cost_millicents,
                "charge_millicents": self.charge_millicents,
                "currency": self.cost_currency,
                "price_book_version": self.price_book_version,
                "unpriced_components": list(self.unpriced_components or []),
                "usage_quantities": dict(self.usage_quantities or {}),
            },
            "summary_text": self.summary_text,
            "generated_source": self.generated_source,
            "generated_at": self.generated_at.isoformat() if self.generated_at else None,
            "generation_count": self.generation_count,
            "delivery_state": self.delivery_state,
            "outbox_event_id": str(self.outbox_event_id) if self.outbox_event_id else None,
            "delivery_note": self.delivery_note,
        }
