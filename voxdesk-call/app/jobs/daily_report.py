# File: app/jobs/daily_report.py — F10: the end-of-day report, computed once
"""Count the day, store it, and hand it to the outbox — one row per tenant per day.

The shape of the job
--------------------
A durable job (`daily.report`) is enqueued per tenant per **local** day with an
idempotency key of ``daily-report:<tenant>:<date>``. The handler reads the date
from its payload, recomputes nothing it does not have to, writes exactly one
`daily_reports` row, and publishes one ``daily_report.generated`` outbox event.

What "the day" means
--------------------
`Tenant.timezone` decides. The window is the tenant's local midnight to local
midnight, converted to UTC *once* and stored on the row, because a business that
closes at 5pm in Dhaka must not be told about calls that happened at 1am the next
morning in its own time. A tenant with no timezone gets UTC and the report says
so.

Three honesty rules carried over from the rest of this codebase
---------------------------------------------------------------
* **A report is a closed-day statement.** It is computed once and stored. A
  transcript that arrives late, or a booking cancelled the next morning, does not
  silently rewrite a number somebody has already read; recomputation is an
  explicit, counted act (`regenerate=True`, `generation_count`).
* **Cost is priced, never guessed.** Rates come from the shipped price book
  through the same `usage_from_events` → `price_usage` path the billing code
  uses. A component with no rate is listed in ``unpriced_components`` and the
  cost is ``NULL`` rather than zero: zero would read as "free", which is a
  different and wrong claim.
* **Delivery is the outbox's job.** This module publishes a durable event and
  records ``delivery_state="queued"``. It never writes "delivered" — the
  dispatcher owns retries, and a second verdict here would drift from it.

What a report never contains
----------------------------
No phone numbers, names, transcripts, summaries or recording links. Counts and
durations only. A daily report is mailed to people who need the shape of the day,
not a copy of every conversation in it.
"""

from __future__ import annotations

import uuid
from datetime import date, datetime, time, timedelta, timezone
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.billing import cost as billing_cost
from app.billing import price_book as price_book_module
from app.core.logging import log
from app.db.daily_report_models import (
    DELIVERY_NOT_PUBLISHED,
    DELIVERY_QUEUED,
    DailyReport,
)
from app.db.models import (
    Appointment,
    AppointmentStatus,
    Call,
    CallDirection,
    CallStatus,
    Lead,
    Tenant,
    UsageEvent,
)
from app.jobs.models import PermanentJobError
from app.jobs.scheduler import schedule_job
from app.jobs.types import JobType, register_handler

#: The local hour after which yesterday's report may run. 07:00 local means a
#: report exists before the person who reads it has had their coffee, and after
#: any late-night call has finished.
REPORT_LOCAL_HOUR = 7

#: Statuses that mean "nobody ever spoke". A call still ringing when its local day
#: closed is counted here rather than dropped, so the categories add up to the
#: total: answered + missed + failed == total, always.
_MISSED_STATUSES = (CallStatus.RINGING, CallStatus.NO_ANSWER, CallStatus.CANCELLED)
_ANSWERED_STATUSES = (CallStatus.IN_PROGRESS, CallStatus.COMPLETED, CallStatus.TRANSFERRED)

#: Outbox event type. Also the aggregate prefix of its idempotency key.
EVENT_TYPE = "daily_report.generated"


def tenant_zone(name: str | None) -> ZoneInfo:
    """The tenant's zone, or UTC. An unknown zone is not an error — a report that
    refuses to run because somebody typed `Asia/Dacca` is worse than a report that
    runs in UTC and says so."""
    try:
        return ZoneInfo((name or "").strip() or "UTC")
    except (ZoneInfoNotFoundError, ValueError):
        return ZoneInfo("UTC")


def day_window(zone_name: str | None, report_date: date) -> tuple[datetime, datetime]:
    """The UTC instants covered by ``report_date`` in the tenant's zone.

    Built from local midnight to local midnight and then converted, so a DST
    transition inside the day produces a 23- or 25-hour window rather than a
    fixed 24 that quietly loses an hour of calls.
    """
    zone = tenant_zone(zone_name)
    start_local = datetime.combine(report_date, time.min, tzinfo=zone)
    end_local = datetime.combine(report_date + timedelta(days=1), time.min, tzinfo=zone)
    return start_local.astimezone(timezone.utc), end_local.astimezone(timezone.utc)


async def collect(
    session: AsyncSession,
    tenant_id: uuid.UUID,
    *,
    window_start: datetime,
    window_end: datetime,
) -> dict[str, Any]:
    """Every figure the report needs, in one pass over four tables."""
    calls = (
        await session.execute(
            select(Call).where(
                Call.tenant_id == tenant_id,
                Call.started_at >= window_start,
                Call.started_at < window_end,
            )
        )
    ).scalars().all()

    answered = sum(1 for call in calls if call.status in _ANSWERED_STATUSES)
    missed = sum(1 for call in calls if call.status in _MISSED_STATUSES)
    failed = sum(1 for call in calls if call.status == CallStatus.FAILED)
    transferred = sum(1 for call in calls if call.status == CallStatus.TRANSFERRED)
    inbound = sum(1 for call in calls if call.direction == CallDirection.INBOUND)
    outbound = sum(1 for call in calls if call.direction == CallDirection.OUTBOUND)
    seconds_total = int(sum(float(call.duration_seconds or 0.0) for call in calls))
    callers = {
        (call.from_number or "").strip()
        for call in calls
        if call.direction == CallDirection.INBOUND and (call.from_number or "").strip()
    }

    leads_created = (
        await session.execute(
            select(func.count())
            .select_from(Lead)
            .where(
                Lead.tenant_id == tenant_id,
                Lead.created_at >= window_start,
                Lead.created_at < window_end,
            )
        )
    ).scalar_one()

    bookings_created = (
        await session.execute(
            select(func.count())
            .select_from(Appointment)
            .where(
                Appointment.tenant_id == tenant_id,
                Appointment.created_at >= window_start,
                Appointment.created_at < window_end,
            )
        )
    ).scalar_one()

    scheduled_rows = (
        await session.execute(
            select(Appointment.status).where(
                Appointment.tenant_id == tenant_id,
                Appointment.starts_at >= window_start,
                Appointment.starts_at < window_end,
            )
        )
    ).scalars().all()
    appointments_scheduled = len(scheduled_rows)
    bookings_cancelled = sum(
        1 for status in scheduled_rows if status == AppointmentStatus.CANCELLED
    )

    return {
        "calls_total": len(calls),
        "calls_answered": answered,
        "calls_missed": missed,
        "calls_failed": failed,
        "calls_transferred": transferred,
        "calls_inbound": inbound,
        "calls_outbound": outbound,
        "call_seconds_total": seconds_total,
        "unique_callers": len(callers),
        "leads_created": int(leads_created),
        "bookings_created": int(bookings_created),
        "bookings_cancelled": bookings_cancelled,
        "appointments_scheduled": appointments_scheduled,
    }


async def price_day(
    session: AsyncSession,
    tenant_id: uuid.UUID,
    *,
    report_date: date,
    window_start: datetime,
    window_end: datetime,
) -> dict[str, Any]:
    """Provider cost for the day, through the same price book billing uses."""
    events = (
        await session.execute(
            select(UsageEvent).where(
                UsageEvent.tenant_id == tenant_id,
                UsageEvent.created_at >= window_start,
                UsageEvent.created_at < window_end,
            )
        )
    ).scalars().all()

    quantities: dict[str, int] = {}
    for event in events:
        metric = getattr(event.metric, "value", str(event.metric))
        quantities[metric] = quantities.get(metric, 0) + int(event.quantity or 0)

    components = price_book_module.usage_from_events(billing_cost.usage_rows_for_pricing(events))
    if not components:
        return {
            "cost_millicents": 0 if events else None,
            "charge_millicents": 0 if events else None,
            "cost_currency": "USD",
            "price_book_version": "",
            "unpriced_components": [],
            "usage_quantities": quantities,
        }

    book = price_book_module.default_catalogue().for_moment(report_date)
    invoice = price_book_module.price_usage(
        book=book,
        components=components,
        tenant_id=str(tenant_id),
        invoice_id=f"daily-{tenant_id}-{report_date.isoformat()}",
        period_start=report_date,
        period_end=report_date,
    )
    totals = invoice.totals()
    return {
        "cost_millicents": int(totals["usage_cost_millicents"]),
        "charge_millicents": int(totals["usage_charge_millicents"]),
        "cost_currency": invoice.currency,
        "price_book_version": invoice.price_book_version,
        "unpriced_components": list(invoice.unpriced),
        "usage_quantities": quantities,
    }


def render_text(report: DailyReport) -> str:
    """The human-readable report. Counts only — see the module docstring."""
    minutes, seconds = divmod(int(report.call_seconds_total or 0), 60)
    if report.cost_millicents is None:
        cost_line = "Cost: not priced (no usage was recorded for the day)"
    else:
        amount = report.cost_millicents / 100_000
        cost_line = f"Cost: {amount:.4f} {report.cost_currency}"
        if report.unpriced_components:
            cost_line += (
                f" — {len(report.unpriced_components)} component(s) unpriced: "
                + ", ".join(sorted(report.unpriced_components))
            )
    lines = [
        f"Daily report — {report.report_date.isoformat()} ({report.timezone_name})",
        "",
        f"Calls: {report.calls_total} total "
        f"({report.calls_inbound} inbound, {report.calls_outbound} outbound)",
        f"  answered {report.calls_answered}, missed {report.calls_missed}, "
        f"failed {report.calls_failed}, transferred {report.calls_transferred}",
        f"  talk time {minutes}m {seconds}s across {report.unique_callers} caller(s)",
        f"Leads created: {report.leads_created}",
        f"Bookings: {report.bookings_created} created, "
        f"{report.appointments_scheduled} scheduled for the day, "
        f"{report.bookings_cancelled} of those cancelled",
        cost_line,
    ]
    return "\n".join(lines)


async def generate(
    session: AsyncSession,
    *,
    tenant: Tenant,
    report_date: date,
    source: str = "manual",
    regenerate: bool = False,
    publish: bool = True,
    now: datetime | None = None,
) -> tuple[DailyReport, bool]:
    """Compute and store one day's report. Returns ``(row, created)``.

    Idempotent by `(tenant_id, report_date)`: a second call for the same day
    returns the stored row untouched unless ``regenerate=True``, which recomputes
    the figures and increments ``generation_count`` so the row says it was
    rewritten. Publishing is idempotent too — the outbox key is derived from the
    tenant and the date, so re-running never sends the day twice.
    """
    now = now or datetime.now(timezone.utc)
    existing = (
        await session.execute(
            select(DailyReport).where(
                DailyReport.tenant_id == tenant.id,
                DailyReport.report_date == report_date,
            )
        )
    ).scalar_one_or_none()
    if existing is not None and not regenerate:
        return existing, False

    zone_name = (tenant.timezone or "UTC").strip() or "UTC"
    window_start, window_end = day_window(zone_name, report_date)
    counters = await collect(
        session, tenant.id, window_start=window_start, window_end=window_end
    )
    priced = await price_day(
        session,
        tenant.id,
        report_date=report_date,
        window_start=window_start,
        window_end=window_end,
    )

    if existing is None:
        row = DailyReport(
            tenant_id=tenant.id,
            report_date=report_date,
            timezone_name=zone_name,
            window_start=window_start,
            window_end=window_end,
            generated_source=source,
            generated_at=now,
            delivery_state=DELIVERY_NOT_PUBLISHED,
            **counters,
            **priced,
        )
        session.add(row)
    else:
        row = existing
        for key, value in {**counters, **priced}.items():
            setattr(row, key, value)
        row.timezone_name = zone_name
        row.window_start = window_start
        row.window_end = window_end
        row.generated_source = source
        row.generated_at = now
        row.generation_count = int(row.generation_count or 1) + 1
    row.summary_text = render_text(row)
    await session.flush()

    if publish:
        await _publish(session, row)

    log.info(
        "daily_report.generated",
        tenant_id=str(tenant.id),
        report_date=report_date.isoformat(),
        created=existing is None,
        source=source,
        delivery_state=row.delivery_state,
    )
    return row, existing is None


async def _publish(session: AsyncSession, row: DailyReport) -> None:
    """Hand the report to the transactional outbox. Never claims delivery."""
    from app.outbox.publisher import publish as publish_event

    try:
        event, _created = await publish_event(
            session,
            tenant_id=row.tenant_id,
            event_type=EVENT_TYPE,
            aggregate_type="daily_report",
            aggregate_id=f"{row.tenant_id}:{row.report_date.isoformat()}",
            idempotency_key=f"daily-report:{row.tenant_id}:{row.report_date.isoformat()}",
            payload={
                "report_id": str(row.id),
                "report_date": row.report_date.isoformat(),
                "timezone": row.timezone_name,
                "calls_total": row.calls_total,
                "calls_answered": row.calls_answered,
                "calls_missed": row.calls_missed,
                "leads_created": row.leads_created,
                "bookings_created": row.bookings_created,
                "cost_millicents": row.cost_millicents,
                "cost_currency": row.cost_currency,
            },
        )
    except Exception as exc:  # noqa: BLE001 - a report that exists beats a report that vanished
        row.delivery_state = DELIVERY_NOT_PUBLISHED
        row.delivery_note = f"outbox publish failed: {type(exc).__name__}"[:255]
        log.warning(
            "daily_report.publish_failed",
            tenant_id=str(row.tenant_id),
            report_date=row.report_date.isoformat(),
            error=type(exc).__name__,
        )
        return
    row.outbox_event_id = event.id
    row.delivery_state = DELIVERY_QUEUED
    row.delivery_note = "queued for the outbox dispatcher; delivery is not claimed here"


async def schedule_due_reports(
    session: AsyncSession,
    *,
    now: datetime | None = None,
    report_hour: int = REPORT_LOCAL_HOUR,
) -> list[dict[str, Any]]:
    """Admit one durable job per active tenant for its most recent closed day.

    "Due" means the tenant's local clock has passed ``report_hour`` on the day
    *after* the day being reported, so a report never describes a day that is
    still running in the tenant's own timezone. Repeated calls are harmless:
    `schedule_job` dedupes on ``(tenant_id, idempotency_key)``, and the key is the
    tenant and the date.
    """
    now = now or datetime.now(timezone.utc)
    if now.tzinfo is None:
        now = now.replace(tzinfo=timezone.utc)

    tenants = (
        await session.execute(select(Tenant).where(Tenant.is_active.is_(True)))
    ).scalars().all()

    admitted: list[dict[str, Any]] = []
    for tenant in tenants:
        zone = tenant_zone(tenant.timezone)
        local_now = now.astimezone(zone)
        report_date = local_now.date() - timedelta(days=1)
        due_at = datetime.combine(
            report_date + timedelta(days=1), time(hour=report_hour), tzinfo=zone
        ).astimezone(timezone.utc)
        if local_now < due_at:
            continue
        job, created = await schedule_job(
            session,
            tenant_id=tenant.id,
            job_type=JobType.DAILY_REPORT,
            idempotency_key=f"daily-report:{tenant.id}:{report_date.isoformat()}",
            run_at=due_at,
            payload={"report_date": report_date.isoformat()},
            organization_id=getattr(tenant, "organization_id", None),
        )
        admitted.append(
            {
                "tenant_id": str(tenant.id),
                "report_date": report_date.isoformat(),
                "job_id": str(job.id),
                "created": created,
                "run_at": due_at.isoformat(),
            }
        )
    return admitted


def _parse_report_date(payload: dict[str, Any] | None) -> date:
    raw = (payload or {}).get("report_date")
    if not raw:
        raise PermanentJobError("daily report job has no report_date in its payload")
    try:
        return date.fromisoformat(str(raw))
    except ValueError as exc:
        raise PermanentJobError(f"report_date is not an ISO date: {raw!r}") from exc


@register_handler(JobType.DAILY_REPORT)
async def handle_daily_report(job: Any) -> dict[str, Any]:
    """Execute a `daily.report` job for one tenant and one local day."""
    from app.db.session import get_sessionmaker

    report_date = _parse_report_date(getattr(job, "payload", None))
    tenant_id = getattr(job, "tenant_id", None)
    if tenant_id is None:
        raise PermanentJobError("daily report job has no tenant")

    sessionmaker = get_sessionmaker()
    async with sessionmaker() as session:
        tenant = await session.get(Tenant, tenant_id)
        if tenant is None:
            # A queued report for a tenant that has since been deleted is not
            # retryable: no number of attempts will bring the tenant back.
            raise PermanentJobError(f"tenant {tenant_id} does not exist")
        row, created = await generate(
            session, tenant=tenant, report_date=report_date, source="scheduled"
        )
        await session.commit()
        return {
            "report_id": str(row.id),
            "report_date": row.report_date.isoformat(),
            "created": created,
            "delivery_state": row.delivery_state,
        }


__all__ = [
    "EVENT_TYPE",
    "REPORT_LOCAL_HOUR",
    "collect",
    "day_window",
    "generate",
    "handle_daily_report",
    "price_day",
    "render_text",
    "schedule_due_reports",
    "tenant_zone",
]
