"""The daily spend cap (``budget_cents_per_day``) must actually block dialling."""
from __future__ import annotations

import json
import uuid
from datetime import datetime, timedelta, timezone

import pytest

from app.core.config import settings
from app.db.enterprise_models import CallPolicy
from app.db.models import UsageEvent, UsageEventType, UsageMetric
from app.db.telephony_models import TelephonyCallSession, TelephonyUsageLedger
from app.telephony import dialer_limits

NOW = datetime(2026, 6, 15, 12, 0, tzinfo=timezone.utc)


@pytest.fixture
def priced(monkeypatch):
    # millicents per minute: 2000 = 2 cents
    monkeypatch.setattr(settings, "cost_unit_prices_json", json.dumps({"voice_minute": 2000}))


async def _budget(db, tenant, cents):
    db.add(CallPolicy(tenant_id=tenant.id, agent_id="", policy_type="concurrency",
                      config={"budget_cents_per_day": cents}, is_enabled=True))
    await db.commit()


async def _event(db, tenant, seconds, *, call_id=None, sid=None, at=NOW):
    db.add(UsageEvent(
        tenant_id=tenant.id, 
        billing_period=at.strftime("%Y-%m"), metric=UsageMetric.VOICE_MINUTE,
        event_type=UsageEventType.VOICE_MINUTE_USED, source_entity_id=call_id or uuid.uuid4(),
        source_reference=sid, quantity=seconds, unit="seconds",
        idempotency_key=uuid.uuid4().hex, created_at=at))
    await db.commit()


async def _ledger(db, tenant, seconds, *, legacy_call_id=None, sid=None, simulation=False, at=NOW):
    row = TelephonyCallSession(
        id=uuid.uuid4(), tenant_id=tenant.id, agent_id="", provider="TWILIO",
        provider_call_id=sid or uuid.uuid4().hex, direction="OUTBOUND",
        from_number="+15550000001", to_number="+15550000002", status="COMPLETED",
        legacy_call_id=legacy_call_id)
    db.add(row)
    await db.flush()
    db.add(TelephonyUsageLedger(
        tenant_id=tenant.id, call_session_id=row.id, idempotency_key=uuid.uuid4().hex,
        is_simulation=simulation, billable_seconds=seconds, recorded_at=at.replace(tzinfo=None)))
    await db.commit()


async def _check(db, tenant):
    return await dialer_limits.check_concurrency_and_rate(db, tenant.id, now=NOW)


async def test_usage_events_count_towards_the_cap(db, tenant_a, priced):
    await _budget(db, tenant_a, 10)
    await _event(db, tenant_a, 300)  # 5 min x 2c = 10c
    verdict = await _check(db, tenant_a)
    assert not verdict.allowed
    assert verdict.reason.startswith("budget_cents_per_day_exceeded")


async def test_session_ledger_counts_towards_the_cap(db, tenant_a, priced):
    await _budget(db, tenant_a, 10)
    await _ledger(db, tenant_a, 300)
    assert not (await _check(db, tenant_a)).allowed


async def test_under_the_cap_is_allowed(db, tenant_a, priced):
    await _budget(db, tenant_a, 10)
    await _event(db, tenant_a, 240)  # 8c
    assert (await _check(db, tenant_a)).allowed


@pytest.mark.parametrize("link", ["legacy_call_id", "call_sid"])
async def test_one_call_in_both_records_is_charged_once(db, tenant_a, priced, link):
    from app.db.models import Call

    call = Call(tenant_id=tenant_a.id,
                call_sid="CAdup", from_number="+15550000001", to_number="+15550000002")
    db.add(call)
    await db.commit()
    await _budget(db, tenant_a, 10)
    await _event(db, tenant_a, 180, call_id=call.id, sid="CAdup")  # 3 min = 6c
    await _ledger(db, tenant_a, 180,
                  legacy_call_id=call.id if link == "legacy_call_id" else None,
                  sid="CAdup" if link == "call_sid" else None)
    assert (await _check(db, tenant_a)).allowed  # 6c, not 12c


async def test_each_call_rounds_up_to_a_whole_minute(db, tenant_a, priced):
    await _budget(db, tenant_a, 4)
    await _event(db, tenant_a, 1)
    await _event(db, tenant_a, 1)  # two started minutes = 4c
    assert not (await _check(db, tenant_a)).allowed


async def test_yesterday_and_simulations_and_other_tenants_are_ignored(db, tenant_a, tenant_b, priced):
    await _budget(db, tenant_a, 2)
    await _event(db, tenant_a, 600, at=NOW - timedelta(days=1))
    await _ledger(db, tenant_a, 600, at=NOW - timedelta(days=1))
    await _ledger(db, tenant_a, 600, simulation=True)
    await _event(db, tenant_b, 600)
    assert (await _check(db, tenant_a)).allowed


async def test_a_cap_without_a_price_blocks_instead_of_assuming_zero(db, tenant_a, monkeypatch):
    monkeypatch.setattr(settings, "cost_unit_prices_json", "")
    await _budget(db, tenant_a, 1000)
    verdict = await _check(db, tenant_a)
    assert not verdict.allowed
    assert verdict.reason.startswith("budget_price_unknown")


async def test_no_cap_means_no_price_is_needed(db, tenant_a, monkeypatch):
    monkeypatch.setattr(settings, "cost_unit_prices_json", "")
    await _event(db, tenant_a, 6000)
    assert (await _check(db, tenant_a)).allowed
