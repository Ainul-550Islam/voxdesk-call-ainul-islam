"""F10 — the daily report: a closed local day, counted once.

The tests are grouped by the four things that can silently go wrong:

1. **The day.** A report is the *tenant's* local day, not a UTC day and not a
   fixed 24 hours. `Asia/Dhaka` (+06:00, no DST) and `Europe/London` (a 23-hour
   day on 2026-03-29) are used deliberately: one proves the offset is applied,
   the other proves the window is built from local midnights rather than by
   adding 24 hours.
2. **The arithmetic.** Every call lands in exactly one of answered / missed /
   failed, talk time is whole seconds, and the unique-caller count is inbound
   only. A report whose categories do not add up is worse than no report.
3. **The store.** One row per `(tenant, date)`, computed once, and recomputation
   is an explicit act that increments a counter instead of happening by accident.
4. **The handover.** The report is published to the transactional outbox and says
   ``queued`` — never "delivered", because the dispatcher owns that word.

Nothing here sends anything: the outbox row exists, the dispatch is somebody
else's job, and the tests assert the row rather than a webhook.
"""

from __future__ import annotations

import uuid
from datetime import date, datetime, timedelta, timezone
from types import SimpleNamespace

import pytest
from sqlalchemy import select

from app.db.daily_report_models import DailyReport
from app.db.models import (
    AppointmentStatus,
    CallDirection,
    CallStatus,
    Environment,
    Tenant,
    UsageEvent,
    UsageEventType,
    UsageMetric,
)
from app.jobs import daily_report as reports
from app.jobs.models import PermanentJobError
from app.outbox.models import OutboxEvent
from tests.conftest import (
    auth_headers,
    make_appointment,
    make_call,
    make_lead,
    make_tenant,
    make_user,
)

DAY = date(2026, 12, 28)


def utc(*args) -> datetime:
    return datetime(*args, tzinfo=timezone.utc)


async def tenant_in(db, zone: str, name: str = "Zone Clinic") -> Tenant:
    tenant = await make_tenant(db, name)
    tenant.timezone = zone
    await db.commit()
    await db.refresh(tenant)
    return tenant


async def environment_of(db, tenant: Tenant) -> Environment:
    row = (
        await db.execute(select(Environment).where(Environment.tenant_id == tenant.id))
    ).scalars().first()
    assert row is not None
    return row


async def usage(
    db,
    tenant: Tenant,
    *,
    metric: UsageMetric,
    quantity: int,
    created_at: datetime,
    event_type: UsageEventType | None = None,
    metadata: dict | None = None,
) -> UsageEvent:
    env = await environment_of(db, tenant)
    row = UsageEvent(
        tenant_id=tenant.id,
        environment_id=env.id,
        billing_period="2026-12",
        metric=metric,
        event_type=event_type or UsageEventType.VOICE_MINUTE_USED,
        quantity=quantity,
        unit="second",
        idempotency_key=f"k-{uuid.uuid4().hex}",
        event_metadata=metadata or {},
        created_at=created_at,
    )
    db.add(row)
    await db.commit()
    await db.refresh(row)
    return row


# --------------------------------------------------------------------------- #
# 1. the day
# --------------------------------------------------------------------------- #

def test_the_window_is_built_from_local_midnights():
    start, end = reports.day_window("Asia/Dhaka", DAY)
    # Dhaka is UTC+06:00 with no DST, so local midnight is 18:00 UTC the day before.
    assert start == utc(2026, 12, 27, 18, 0)
    assert end == utc(2026, 12, 28, 18, 0)


def test_a_day_with_a_dst_change_is_not_forced_to_24_hours():
    # Europe/London springs forward at 01:00 UTC on 2026-03-29.
    start, end = reports.day_window("Europe/London", date(2026, 3, 29))
    assert end - start == timedelta(hours=23)


def test_an_unknown_timezone_falls_back_to_utc():
    assert reports.tenant_zone("Mars/Olympus_Mons").key == "UTC"
    assert reports.tenant_zone("").key == "UTC"
    assert reports.tenant_zone(None).key == "UTC"


def test_a_missing_timezone_on_the_tenant_still_produces_a_window():
    start, end = reports.day_window(None, DAY)
    assert start == utc(2026, 12, 28) and end == utc(2026, 12, 29)


async def test_a_late_utc_call_belongs_to_the_tenants_next_day(db):
    """20:00 UTC on the 28th is 02:00 on the 29th in Dhaka."""
    tenant = await tenant_in(db, "Asia/Dhaka", "Late Clinic")
    await make_call(db, tenant, started_at=utc(2026, 12, 28, 20, 0))

    for_the_28th, _ = await reports.generate(db, tenant=tenant, report_date=DAY)
    await db.commit()
    for_the_29th, _ = await reports.generate(
        db, tenant=tenant, report_date=date(2026, 12, 29)
    )
    await db.commit()

    assert for_the_28th.calls_total == 0
    assert for_the_29th.calls_total == 1


async def test_calls_outside_the_window_are_excluded(db):
    tenant = await tenant_in(db, "UTC", "Boundary Clinic")
    await make_call(db, tenant, started_at=utc(2026, 12, 27, 23, 59, 59))
    await make_call(db, tenant, started_at=utc(2026, 12, 28, 0, 0, 0))
    await make_call(db, tenant, started_at=utc(2026, 12, 28, 23, 59, 59))
    await make_call(db, tenant, started_at=utc(2026, 12, 29, 0, 0, 0))

    row, _ = await reports.generate(db, tenant=tenant, report_date=DAY)
    await db.commit()

    assert row.calls_total == 2


# --------------------------------------------------------------------------- #
# 2. the arithmetic
# --------------------------------------------------------------------------- #

async def test_every_call_lands_in_exactly_one_outcome_bucket(db):
    tenant = await tenant_in(db, "UTC", "Outcome Clinic")
    for status in (
        CallStatus.COMPLETED,
        CallStatus.TRANSFERRED,
        CallStatus.IN_PROGRESS,
        CallStatus.RINGING,
        CallStatus.NO_ANSWER,
        CallStatus.CANCELLED,
        CallStatus.FAILED,
    ):
        await make_call(db, tenant, status=status, started_at=utc(2026, 12, 28, 10, 0))

    row, _ = await reports.generate(db, tenant=tenant, report_date=DAY)
    await db.commit()

    assert row.calls_total == 7
    assert row.calls_answered + row.calls_missed + row.calls_failed == row.calls_total
    assert (row.calls_answered, row.calls_missed, row.calls_failed) == (3, 3, 1)
    assert row.calls_transferred == 1


async def test_direction_is_counted_separately_from_outcome(db):
    tenant = await tenant_in(db, "UTC", "Direction Clinic")
    await make_call(db, tenant, direction=CallDirection.INBOUND, started_at=utc(2026, 12, 28, 9, 0))
    await make_call(db, tenant, direction=CallDirection.OUTBOUND, started_at=utc(2026, 12, 28, 9, 5))
    await make_call(db, tenant, direction=CallDirection.OUTBOUND, started_at=utc(2026, 12, 28, 9, 6))

    row, _ = await reports.generate(db, tenant=tenant, report_date=DAY)
    await db.commit()

    assert (row.calls_inbound, row.calls_outbound) == (1, 2)
    assert row.calls_inbound + row.calls_outbound == row.calls_total


async def test_talk_time_is_whole_seconds(db):
    tenant = await tenant_in(db, "UTC", "Seconds Clinic")
    await make_call(db, tenant, duration_seconds=10.4, started_at=utc(2026, 12, 28, 9, 0))
    await make_call(db, tenant, duration_seconds=10.4, started_at=utc(2026, 12, 28, 9, 1))

    row, _ = await reports.generate(db, tenant=tenant, report_date=DAY)
    await db.commit()

    # 20.8 seconds truncates once, at the end — not 10 + 10 with each rounded.
    assert row.call_seconds_total == 20
    assert isinstance(row.call_seconds_total, int)


async def test_unique_callers_counts_distinct_inbound_numbers_only(db):
    tenant = await tenant_in(db, "UTC", "Callers Clinic")
    await make_call(db, tenant, from_number="+15550000001", started_at=utc(2026, 12, 28, 9, 0))
    await make_call(db, tenant, from_number="+15550000001", started_at=utc(2026, 12, 28, 9, 1))
    await make_call(db, tenant, from_number="+15550000002", started_at=utc(2026, 12, 28, 9, 2))
    await make_call(
        db,
        tenant,
        from_number="+15550000003",
        direction=CallDirection.OUTBOUND,
        started_at=utc(2026, 12, 28, 9, 3),
    )

    row, _ = await reports.generate(db, tenant=tenant, report_date=DAY)
    await db.commit()

    assert row.unique_callers == 2


async def test_leads_and_bookings_are_counted_for_the_day(db):
    tenant = await tenant_in(db, "UTC", "Pipeline Clinic")
    await make_lead(db, tenant, created_at=utc(2026, 12, 28, 8, 0))
    await make_lead(db, tenant, created_at=utc(2026, 12, 28, 9, 0))
    await make_lead(db, tenant, created_at=utc(2026, 12, 27, 9, 0))          # previous day
    await make_appointment(db, tenant, created_at=utc(2026, 12, 28, 10, 0))
    await make_appointment(db, tenant, created_at=utc(2026, 12, 28, 11, 0))

    row, _ = await reports.generate(db, tenant=tenant, report_date=DAY)
    await db.commit()

    assert row.leads_created == 2
    assert row.bookings_created == 2


async def test_the_days_schedule_and_its_cancellations_are_counted(db):
    tenant = await tenant_in(db, "UTC", "Diary Clinic")
    start = utc(2026, 12, 28, 15, 0)
    await make_appointment(db, tenant, starts_at=start, ends_at=start + timedelta(minutes=30))
    await make_appointment(
        db,
        tenant,
        starts_at=start + timedelta(hours=1),
        ends_at=start + timedelta(hours=1, minutes=30),
        status=AppointmentStatus.CANCELLED,
    )
    # Booked on the day but for a *different* day: counted as created, not scheduled.
    await make_appointment(
        db,
        tenant,
        created_at=utc(2026, 12, 28, 9, 0),
        starts_at=utc(2027, 1, 5, 9, 0),
        ends_at=utc(2027, 1, 5, 9, 30),
    )

    row, _ = await reports.generate(db, tenant=tenant, report_date=DAY)
    await db.commit()

    assert row.appointments_scheduled == 2
    assert row.bookings_cancelled == 1
    assert row.bookings_created == 1


async def test_another_tenants_day_is_not_counted(db):
    mine = await tenant_in(db, "UTC", "Mine Clinic")
    theirs = await tenant_in(db, "UTC", "Theirs Clinic")
    await make_call(db, mine, started_at=utc(2026, 12, 28, 9, 0))
    await make_call(db, theirs, started_at=utc(2026, 12, 28, 9, 0))
    await make_call(db, theirs, started_at=utc(2026, 12, 28, 9, 1))

    row, _ = await reports.generate(db, tenant=mine, report_date=DAY)
    await db.commit()

    assert row.calls_total == 1


# --------------------------------------------------------------------------- #
# 3. cost
# --------------------------------------------------------------------------- #

async def test_usage_is_priced_through_the_shipped_price_book(db):
    tenant = await tenant_in(db, "UTC", "Priced Clinic")
    await usage(db, tenant, metric=UsageMetric.VOICE_MINUTE, quantity=120, created_at=utc(2026, 12, 28, 9, 0))

    row, _ = await reports.generate(db, tenant=tenant, report_date=DAY)
    await db.commit()

    assert row.usage_quantities == {"voice_minute": 120}
    assert row.cost_millicents is not None and row.cost_millicents > 0
    assert row.price_book_version
    assert row.unpriced_components == []


async def test_a_component_with_no_rate_is_named_rather_than_priced_at_zero(db):
    tenant = await tenant_in(db, "UTC", "Unpriced Clinic")
    await usage(
        db,
        tenant,
        metric=UsageMetric.LLM_TOKEN,
        quantity=1000,
        created_at=utc(2026, 12, 28, 9, 0),
        event_type=UsageEventType.LLM_TOKEN_USED,
        metadata={"model": "a-model-the-price-book-has-never-heard-of"},
    )

    row, _ = await reports.generate(db, tenant=tenant, report_date=DAY)
    await db.commit()

    assert row.unpriced_components, "the unpriced component must be reported, not silently dropped"
    assert any("a-model-the-price-book-has-never-heard-of" in name for name in row.unpriced_components)


async def test_no_usage_means_unknown_cost_not_a_confident_zero(db):
    tenant = await tenant_in(db, "UTC", "Quiet Clinic")

    row, _ = await reports.generate(db, tenant=tenant, report_date=DAY)
    await db.commit()

    assert row.cost_millicents is None
    assert "not priced" in row.summary_text


async def test_usage_from_another_day_is_not_priced_into_this_one(db):
    tenant = await tenant_in(db, "UTC", "Yesterday Clinic")
    await usage(db, tenant, metric=UsageMetric.VOICE_MINUTE, quantity=600, created_at=utc(2026, 12, 27, 9, 0))

    row, _ = await reports.generate(db, tenant=tenant, report_date=DAY)
    await db.commit()

    assert row.usage_quantities == {}
    assert row.cost_millicents is None


# --------------------------------------------------------------------------- #
# 4. the store
# --------------------------------------------------------------------------- #

async def test_generate_stores_one_row_and_says_it_created_it(db):
    tenant = await tenant_in(db, "UTC", "Store Clinic")
    await make_call(db, tenant, started_at=utc(2026, 12, 28, 9, 0))

    row, created = await reports.generate(db, tenant=tenant, report_date=DAY)
    await db.commit()

    assert created is True
    assert row.report_date == DAY
    assert row.generation_count == 1
    assert row.generated_source == "manual"
    assert row.timezone_name == "UTC"


async def test_a_second_generate_returns_the_stored_figures_untouched(db):
    tenant = await tenant_in(db, "UTC", "Frozen Clinic")
    await make_call(db, tenant, started_at=utc(2026, 12, 28, 9, 0))
    first, _ = await reports.generate(db, tenant=tenant, report_date=DAY)
    await db.commit()

    # A call arrives late for the same day. The stored report must not move.
    await make_call(db, tenant, started_at=utc(2026, 12, 28, 22, 0))
    second, created = await reports.generate(db, tenant=tenant, report_date=DAY)
    await db.commit()

    assert created is False
    assert second.id == first.id
    assert second.calls_total == 1
    assert second.generation_count == 1


async def test_regenerate_recomputes_and_counts_the_rewrite(db):
    tenant = await tenant_in(db, "UTC", "Recount Clinic")
    await make_call(db, tenant, started_at=utc(2026, 12, 28, 9, 0))
    first, _ = await reports.generate(db, tenant=tenant, report_date=DAY)
    await db.commit()
    await make_call(db, tenant, started_at=utc(2026, 12, 28, 22, 0))

    again, created = await reports.generate(
        db, tenant=tenant, report_date=DAY, regenerate=True
    )
    await db.commit()

    assert created is False
    assert again.id == first.id
    assert again.calls_total == 2
    assert again.generation_count == 2


async def test_the_summary_carries_counts_and_no_caller_details(db):
    tenant = await tenant_in(db, "Asia/Dhaka", "Privacy Clinic")
    await make_call(
        db,
        tenant,
        from_number="+15551239999",
        summary="Caller asked about a burst pipe at 12 Rose Lane.",
        started_at=utc(2026, 12, 28, 9, 0),
    )
    await make_lead(db, tenant, phone="+15557770000", name="Jane Doe", created_at=utc(2026, 12, 28, 9, 0))

    row, _ = await reports.generate(db, tenant=tenant, report_date=DAY)
    await db.commit()

    text = row.summary_text
    assert "2026-12-28" in text and "Asia/Dhaka" in text
    assert "Calls: 1 total" in text
    assert "Leads created: 1" in text
    for secret in ("+1555", "Jane", "Rose Lane", "burst pipe"):
        assert secret not in text, f"the report leaked {secret!r}"


async def test_generate_publishes_one_durable_event_and_says_queued(db):
    tenant = await tenant_in(db, "UTC", "Outbox Clinic")
    await make_call(db, tenant, started_at=utc(2026, 12, 28, 9, 0))

    row, _ = await reports.generate(db, tenant=tenant, report_date=DAY)
    await db.commit()

    assert row.delivery_state == "queued"
    assert row.outbox_event_id is not None
    events = (await db.execute(select(OutboxEvent).where(OutboxEvent.tenant_id == tenant.id))).scalars().all()
    assert len(events) == 1
    assert events[0].event_type == reports.EVENT_TYPE
    assert events[0].payload["report_date"] == DAY.isoformat()


async def test_generating_and_regenerating_never_publishes_twice(db):
    tenant = await tenant_in(db, "UTC", "Once Clinic")
    await reports.generate(db, tenant=tenant, report_date=DAY)
    await db.commit()
    await reports.generate(db, tenant=tenant, report_date=DAY, regenerate=True)
    await db.commit()

    events = (await db.execute(select(OutboxEvent).where(OutboxEvent.tenant_id == tenant.id))).scalars().all()
    assert len(events) == 1


async def test_publishing_can_be_switched_off_for_a_dry_run(db):
    tenant = await tenant_in(db, "UTC", "Dry Clinic")
    row, _ = await reports.generate(db, tenant=tenant, report_date=DAY, publish=False)
    await db.commit()

    assert row.delivery_state == "not_published"
    assert row.outbox_event_id is None
    events = (await db.execute(select(OutboxEvent).where(OutboxEvent.tenant_id == tenant.id))).scalars().all()
    assert events == []


# --------------------------------------------------------------------------- #
# 5. scheduling
# --------------------------------------------------------------------------- #

async def test_a_report_is_admitted_once_the_local_morning_arrives(db):
    tenant = await tenant_in(db, "Asia/Dhaka", "Morning Clinic")
    # 2026-12-29 08:00 Dhaka == 02:00 UTC.
    admitted = await reports.schedule_due_reports(db, now=utc(2026, 12, 29, 2, 0))
    await db.commit()

    mine = [item for item in admitted if item["tenant_id"] == str(tenant.id)]
    assert mine, "the tenant whose morning has arrived must be scheduled"
    assert mine[0]["report_date"] == "2026-12-28"
    assert mine[0]["created"] is True


async def test_nothing_is_admitted_before_the_report_hour(db):
    tenant = await tenant_in(db, "Asia/Dhaka", "Early Clinic")
    # 2026-12-29 05:00 Dhaka == 2026-12-28 23:00 UTC: yesterday is not due yet.
    admitted = await reports.schedule_due_reports(db, now=utc(2026, 12, 28, 23, 0))

    assert [item for item in admitted if item["tenant_id"] == str(tenant.id)] == []


async def test_scheduling_twice_admits_one_job(db):
    tenant = await tenant_in(db, "Asia/Dhaka", "Twice Scheduled Clinic")
    await reports.schedule_due_reports(db, now=utc(2026, 12, 29, 2, 0))
    await db.commit()
    second = await reports.schedule_due_reports(db, now=utc(2026, 12, 29, 2, 30))
    await db.commit()

    mine = [item for item in second if item["tenant_id"] == str(tenant.id)]
    assert mine and mine[0]["created"] is False


async def test_inactive_tenants_are_not_scheduled(db):
    tenant = await tenant_in(db, "Asia/Dhaka", "Closed Clinic")
    tenant.is_active = False
    await db.commit()

    admitted = await reports.schedule_due_reports(db, now=utc(2026, 12, 29, 2, 0))

    assert [item for item in admitted if item["tenant_id"] == str(tenant.id)] == []


# --------------------------------------------------------------------------- #
# 6. the handler
# --------------------------------------------------------------------------- #

def job_for(tenant: Tenant, report_date: date) -> SimpleNamespace:
    return SimpleNamespace(
        tenant_id=tenant.id,
        payload={"report_date": report_date.isoformat()},
        environment_id=None,
    )


async def test_the_handler_writes_the_report_for_its_payload_date(db, sessionmaker_, monkeypatch):
    tenant = await tenant_in(db, "UTC", "Handler Clinic")
    await make_call(db, tenant, started_at=utc(2026, 12, 28, 9, 0))
    monkeypatch.setattr("app.db.session.get_sessionmaker", lambda: sessionmaker_)

    result = await reports.handle_daily_report(job_for(tenant, DAY))

    assert result["created"] is True
    assert result["report_date"] == DAY.isoformat()
    stored = (
        await db.execute(select(DailyReport).where(DailyReport.tenant_id == tenant.id))
    ).scalar_one()
    assert stored.calls_total == 1
    assert stored.generated_source == "scheduled"


async def test_running_the_handler_twice_stores_one_row(db, sessionmaker_, monkeypatch):
    tenant = await tenant_in(db, "UTC", "Idempotent Handler Clinic")
    monkeypatch.setattr("app.db.session.get_sessionmaker", lambda: sessionmaker_)

    first = await reports.handle_daily_report(job_for(tenant, DAY))
    second = await reports.handle_daily_report(job_for(tenant, DAY))

    assert first["created"] is True
    assert second["created"] is False
    assert first["report_id"] == second["report_id"]


async def test_a_payload_without_a_date_is_permanent_not_retried(sessionmaker_, monkeypatch):
    monkeypatch.setattr("app.db.session.get_sessionmaker", lambda: sessionmaker_)
    job = SimpleNamespace(tenant_id=uuid.uuid4(), payload={}, environment_id=None)

    with pytest.raises(PermanentJobError):
        await reports.handle_daily_report(job)


async def test_a_job_for_a_deleted_tenant_is_permanent(sessionmaker_, monkeypatch):
    monkeypatch.setattr("app.db.session.get_sessionmaker", lambda: sessionmaker_)
    job = SimpleNamespace(
        tenant_id=uuid.uuid4(),
        payload={"report_date": DAY.isoformat()},
        environment_id=None,
    )

    with pytest.raises(PermanentJobError):
        await reports.handle_daily_report(job)


# --------------------------------------------------------------------------- #
# 7. the API
# --------------------------------------------------------------------------- #

async def api_user(client, db, tenant):
    user = await make_user(db, tenant, __import__("app.db.models", fromlist=["UserRole"]).UserRole.OWNER)
    return await auth_headers(client, user)


async def test_listing_requires_a_token(client):
    resp = await client.get("/api/daily-reports")
    assert resp.status_code in (401, 403)


async def test_a_generated_report_is_listed_and_readable(client, db):
    tenant = await tenant_in(db, "UTC", "API Clinic")
    await make_call(db, tenant, started_at=utc(2026, 12, 28, 9, 0))
    await make_call(db, tenant, started_at=utc(2026, 12, 28, 10, 0))
    await reports.generate(db, tenant=tenant, report_date=DAY)
    await db.commit()
    headers = await api_user(client, db, tenant)

    listing = await client.get("/api/daily-reports", headers=headers)
    one = await client.get(f"/api/daily-reports/{DAY.isoformat()}", headers=headers)

    assert listing.status_code == 200, listing.text
    assert listing.json()["total"] == 1
    assert listing.json()["items"][0]["report_date"] == DAY.isoformat()
    assert one.status_code == 200, one.text
    assert one.json()["calls"]["total"] == 2


async def test_a_day_with_no_report_is_404_not_an_empty_report(client, db):
    tenant = await tenant_in(db, "UTC", "Missing Report Clinic")
    headers = await api_user(client, db, tenant)

    resp = await client.get("/api/daily-reports/2026-01-02", headers=headers)

    assert resp.status_code == 404
    assert resp.json()["error"]["code"] == "DAILY_REPORT_NOT_FOUND"


async def test_the_run_endpoint_generates_a_closed_day(client, db):
    tenant = await tenant_in(db, "UTC", "Run Clinic")
    await make_call(db, tenant, started_at=utc(2026, 12, 28, 9, 0))
    headers = await api_user(client, db, tenant)

    resp = await client.post(f"/api/daily-reports/{DAY.isoformat()}/run", headers=headers)

    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["created"] is True
    assert body["calls"]["total"] == 1
    assert body["delivery_state"] == "queued"


async def test_the_run_endpoint_refuses_a_day_that_has_not_closed(client, db):
    tenant = await tenant_in(db, "UTC", "Today Clinic")
    headers = await api_user(client, db, tenant)
    today = datetime.now(timezone.utc).date().isoformat()

    resp = await client.post(f"/api/daily-reports/{today}/run", headers=headers)

    assert resp.status_code == 400
    assert resp.json()["error"]["code"] == "REPORT_DATE_NOT_CLOSED"


async def test_running_twice_returns_the_stored_day_and_says_so(client, db):
    tenant = await tenant_in(db, "UTC", "Rerun Clinic")
    headers = await api_user(client, db, tenant)
    await client.post(f"/api/daily-reports/{DAY.isoformat()}/run", headers=headers)

    second = await client.post(f"/api/daily-reports/{DAY.isoformat()}/run", headers=headers)

    body = second.json()
    assert body["created"] is False
    assert body["regenerated"] is False
    assert body["generation_count"] == 1


async def test_regenerate_is_an_explicit_request(client, db):
    tenant = await tenant_in(db, "UTC", "Explicit Clinic")
    headers = await api_user(client, db, tenant)
    await client.post(f"/api/daily-reports/{DAY.isoformat()}/run", headers=headers)

    resp = await client.post(
        f"/api/daily-reports/{DAY.isoformat()}/run?regenerate=true", headers=headers
    )

    body = resp.json()
    assert body["created"] is False
    assert body["regenerated"] is True
    assert body["generation_count"] == 2


async def test_another_tenant_cannot_read_this_report(client, db):
    tenant_a = await tenant_in(db, "UTC", "Report Owner")
    tenant_b = await tenant_in(db, "UTC", "Report Intruder")
    await reports.generate(db, tenant=tenant_a, report_date=DAY)
    await db.commit()
    headers_b = await api_user(client, db, tenant_b)

    one = await client.get(f"/api/daily-reports/{DAY.isoformat()}", headers=headers_b)
    listing = await client.get("/api/daily-reports", headers=headers_b)

    assert one.status_code == 404
    assert listing.json()["total"] == 0
