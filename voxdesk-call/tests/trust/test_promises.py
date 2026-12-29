"""P2 — the Promise Ledger: what the agent promised, and what happened to it.

The tests are written against the *sentences a caller actually says and hears*, in
Bangla and English, because the whole point of the ledger is that a Bengali
"কাল ১০টায় ফোন করব" is tracked as precisely as "I'll call you back tomorrow at
10am". Detection is deterministic, so these assertions are exact rather than
"roughly one promise".
"""

from __future__ import annotations

from datetime import datetime, timedelta

import pytest
from sqlalchemy import select

from app.alerts import evaluator
from app.db.models import Turn
from app.db.trust_models import CallPromise
from app.trust import promises
from tests.conftest import make_call, make_tenant

NOW = datetime(2026, 12, 26, 9, 0, 0)


# --------------------------------------------------------------------------- #
# detection
# --------------------------------------------------------------------------- #

def test_english_promise_with_deadline_is_detected():
    found = promises.detect_promises(
        "Sorry about the wait. I will call you back tomorrow at 10am. Thank you.",
        now=NOW,
    )
    assert len(found) == 1
    promise = found[0]
    assert promise.category == "callback"
    assert promise.language == "en"
    assert "call you back" in promise.quote
    assert promise.due_at == datetime(2026, 12, 27, 10, 0)
    assert promise.confidence > 0.7


def test_bangla_promise_with_deadline_is_detected():
    found = promises.detect_promises(
        "আপনার সমস্যাটি দেখছি। আগামীকাল সকাল ১০টায় ফোন করে জানাব। ধন্যবাদ।",
        now=NOW,
    )
    assert len(found) == 1
    promise = found[0]
    assert promise.category == "callback"
    assert promise.language == "bn"
    assert promise.due_at is not None
    assert promise.due_at.date() == (NOW + timedelta(days=1)).date()
    assert "ফোন" in promise.quote


def test_a_promise_without_a_deadline_is_kept_but_undated():
    found = promises.detect_promises("I will email you the quote shortly.", now=NOW)
    assert len(found) == 1
    assert found[0].due_at is None
    # No deadline is a fact, not a missing value to guess at.
    assert found[0].confidence < 0.8


def test_a_refusal_is_not_a_promise():
    """The classic false positive: "I can't call you back" is the opposite."""
    assert promises.detect_promises("I can't call you back. Please visit the branch.", now=NOW) == []
    assert promises.detect_promises("দুঃখিত, আমি ফোন করতে পারব না।", now=NOW) == []


def test_relative_business_day_deadline_skips_the_weekend():
    friday = datetime(2026, 12, 25, 15, 0)  # a Friday
    due = promises.resolve_due("We will process it within 1 business day.", now=friday)
    assert due is not None
    assert due.weekday() < 5, "a Monday-to-Friday promise must not land on a Saturday"


def test_two_promises_in_one_call_are_both_recorded():
    found = promises.detect_promises(
        "I will call you back tomorrow. Also, we will refund the extra charge within 2 days.",
        now=NOW,
    )
    categories = sorted(p.category for p in found)
    assert categories == ["callback", "refund"]


# --------------------------------------------------------------------------- #
# persistence
# --------------------------------------------------------------------------- #

@pytest.mark.asyncio
async def test_extraction_is_idempotent_and_tenant_scoped(db):
    tenant = await make_tenant(db)
    call = await make_call(db, tenant)
    db.add(Turn(call_id=call.id, speaker="ASSISTANT", text="I will call you back tomorrow at 10am."))
    await db.commit()

    first = await promises.extract_for_call(db, tenant_id=tenant.id, call_id=call.id)
    second = await promises.extract_for_call(db, tenant_id=tenant.id, call_id=call.id)
    assert len(first) == 1
    assert [r.id for r in first] == [r.id for r in second], "re-running must not duplicate"

    rows = (await db.scalars(select(CallPromise).where(CallPromise.tenant_id == tenant.id))).all()
    assert len(rows) == 1
    assert rows[0].status == "pending"


@pytest.mark.asyncio
async def test_another_tenants_promise_is_not_visible(db):
    tenant_a = await make_tenant(db, "Tenant A")
    tenant_b = await make_tenant(db, "Tenant B")
    call_a = await make_call(db, tenant_a)
    await promises.record_promises(
        db,
        tenant_id=tenant_a.id,
        call_id=call_a.id,
        detected=promises.detect_promises("I will call you back tomorrow.", now=NOW),
    )
    await db.commit()

    visible = (
        await db.scalars(select(CallPromise).where(CallPromise.tenant_id == tenant_b.id))
    ).all()
    assert visible == []


# --------------------------------------------------------------------------- #
# breach scan
# --------------------------------------------------------------------------- #

@pytest.mark.asyncio
async def test_scan_marks_overdue_promises_breached(db):
    tenant = await make_tenant(db)
    call = await make_call(db, tenant)
    rows = await promises.record_promises(
        db,
        tenant_id=tenant.id,
        call_id=call.id,
        detected=[
            promises.DetectedPromise(
                text="I will call you back today.",
                quote="call you back",
                category="callback",
                language="en",
                confidence=0.8,
                due_at=NOW - timedelta(hours=2),
            )
        ],
    )
    await db.commit()
    assert rows[0].status == "pending"

    scan = await promises.scan_tenant(db, tenant_id=tenant.id, now=NOW, alert=False)
    await db.commit()

    assert scan.count == 1
    refreshed = (
        await db.scalars(select(CallPromise).where(CallPromise.id == rows[0].id))
    ).one()
    assert refreshed.status == "breached"
    assert refreshed.breached_at == NOW


@pytest.mark.asyncio
async def test_a_promise_without_a_deadline_is_counted_not_breached(db):
    tenant = await make_tenant(db)
    call = await make_call(db, tenant)
    await promises.record_promises(
        db,
        tenant_id=tenant.id,
        call_id=call.id,
        detected=promises.detect_promises("I will send you the details.", now=NOW),
    )
    await db.commit()

    scan = await promises.scan_tenant(db, tenant_id=tenant.id, now=NOW + timedelta(days=30), alert=False)
    assert scan.count == 0
    assert scan.overdue_without_deadline == 1


@pytest.mark.asyncio
async def test_a_kept_promise_is_never_breached(db):
    tenant = await make_tenant(db)
    call = await make_call(db, tenant)
    rows = await promises.record_promises(
        db,
        tenant_id=tenant.id,
        call_id=call.id,
        detected=[
            promises.DetectedPromise(
                text="I will call you back today.",
                quote="call you back",
                category="callback",
                language="en",
                confidence=0.8,
                due_at=NOW + timedelta(hours=1),
            )
        ],
    )
    await db.commit()
    await promises.set_status(
        db, tenant_id=tenant.id, promise_id=rows[0].id, status="kept", actor="agent:1"
    )
    await db.commit()

    scan = await promises.scan_tenant(db, tenant_id=tenant.id, now=NOW + timedelta(days=1), alert=False)
    assert scan.count == 0


# --------------------------------------------------------------------------- #
# escalation through the existing alert rules
# --------------------------------------------------------------------------- #

def test_promise_breaches_is_a_registered_alert_metric():
    """P2's "alerts through existing alert rules" is a metric, not a second notifier."""
    assert "promise_breaches" in evaluator.METRICS


@pytest.mark.asyncio
async def test_breach_count_feeds_the_metric(db):
    tenant = await make_tenant(db)
    call = await make_call(db, tenant)
    await promises.record_promises(
        db,
        tenant_id=tenant.id,
        call_id=call.id,
        detected=[
            promises.DetectedPromise(
                text="I will call you back today.",
                quote="call you back",
                category="callback",
                language="en",
                confidence=0.8,
                due_at=NOW - timedelta(hours=1),
            )
        ],
    )
    await db.commit()
    await promises.scan_tenant(db, tenant_id=tenant.id, now=NOW, alert=False)
    await db.commit()

    count = await promises.promise_breach_count(db, tenant.id, since=NOW - timedelta(hours=3))
    assert count == 1
    sampled = await evaluator.sample_metric(
        db, tenant_id=tenant.id, metric="promise_breaches", window_minutes=180, now=NOW
    )
    assert sampled == 1.0


@pytest.mark.asyncio
async def test_status_change_writes_an_audit_row(db):
    from app.db.models import AuditLog

    tenant = await make_tenant(db)
    call = await make_call(db, tenant)
    rows = await promises.record_promises(
        db,
        tenant_id=tenant.id,
        call_id=call.id,
        detected=promises.detect_promises("I will call you back tomorrow.", now=NOW),
    )
    await db.commit()

    await promises.set_status(
        db,
        tenant_id=tenant.id,
        promise_id=rows[0].id,
        status="kept",
        note="called at 10:05",
        actor="user:42",
    )
    await db.commit()

    audits = (
        await db.scalars(select(AuditLog).where(AuditLog.tenant_id == tenant.id))
    ).all()
    assert any("promise_status_changed" in str(getattr(row, "event_type", "")) for row in audits)
