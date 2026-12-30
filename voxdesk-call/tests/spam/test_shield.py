"""P20: spam shield. The allow list wins; a blocked call starts no model or voice; every block is logged and reversible.

The inbound webhook is exercised for real. Signature verification and tenant lookup are
stubbed, and the agent-config resolver is replaced with one that fails the test if reached.
"""

from __future__ import annotations


import pytest
from sqlalchemy import select

from app.auth.service import record_audit  # noqa: F401  (imported so audit wiring is loaded)
from app.db.models import AuditLog, Call
from app.db.spam_models import BlockedCaller, SpamEvent
from app.spam import shield
from tests.acd_support import live_call, production

CALLER = "+15551230000"  # the number live_call() uses


async def _screen(db, tenant, *, sid="CAtest1", from_number=CALLER, stir=""):
    verdict = await shield.screen_inbound(
        db, tenant_id=tenant.id, call_sid=sid, from_number=from_number,
        to_number=tenant.twilio_number or "+15550000000", stir_verstat=stir,
    )
    await db.commit()
    return verdict


@pytest.mark.asyncio
async def test_a_blocked_number_is_blocked_logged_and_audited(db, tenant_a, owner_a):
    await shield.add_entry(db, tenant_id=tenant_a.id, number=CALLER, list_kind="block",
                           reason="robocaller", actor_user_id=owner_a.id)
    await db.commit()
    verdict = await _screen(db, tenant_a)
    assert verdict.blocked is True
    assert verdict.rule == "blocklist"
    events = (await db.execute(select(SpamEvent).where(SpamEvent.tenant_id == tenant_a.id))).scalars().all()
    assert len(events) == 1 and events[0].decision == "blocked"
    audit = (await db.execute(select(AuditLog).where(AuditLog.tenant_id == tenant_a.id))).scalars().all()
    assert any(row.event_type == "spam.blocked" for row in audit)


@pytest.mark.asyncio
async def test_allow_list_wins_over_the_burst_rule(db, tenant_a, owner_a):
    env = await production(db, tenant_a)
    for _ in range(shield.BURST_LIMIT):
        await live_call(db, tenant_a, env)  # five recent calls from the same number
    await shield.add_entry(db, tenant_id=tenant_a.id, number=CALLER, list_kind="allow",
                           reason="our supplier", actor_user_id=owner_a.id)
    await db.commit()
    verdict = await _screen(db, tenant_a)
    assert verdict.blocked is False
    assert verdict.decision == "allowed"


@pytest.mark.asyncio
async def test_a_burst_of_calls_from_one_number_is_blocked(db, tenant_a):
    env = await production(db, tenant_a)
    for _ in range(shield.BURST_LIMIT):
        await live_call(db, tenant_a, env)
    verdict = await _screen(db, tenant_a)
    assert verdict.blocked is True
    assert verdict.rule == "call_burst"


@pytest.mark.asyncio
async def test_a_failed_attestation_is_flagged_but_the_call_goes_on(db, tenant_a):
    verdict = await _screen(db, tenant_a, stir=shield.ATTESTATION_FAILED)
    assert verdict.blocked is False
    assert verdict.decision == "flagged"
    assert verdict.rule == "attestation_failed"
    rows = (await db.execute(select(SpamEvent).where(SpamEvent.tenant_id == tenant_a.id))).scalars().all()
    assert len(rows) == 1 and rows[0].decision == "flagged"


@pytest.mark.asyncio
async def test_a_redelivered_webhook_does_not_record_a_second_event(db, tenant_a, owner_a):
    await shield.add_entry(db, tenant_id=tenant_a.id, number=CALLER, list_kind="block",
                           reason="", actor_user_id=owner_a.id)
    await db.commit()
    first = await _screen(db, tenant_a, sid="CAsame")
    second = await _screen(db, tenant_a, sid="CAsame")
    assert first.blocked and second.blocked
    rows = (await db.execute(select(SpamEvent).where(SpamEvent.call_sid == "CAsame"))).scalars().all()
    assert len(rows) == 1


@pytest.mark.asyncio
async def test_reversing_a_block_allows_the_number_and_cannot_be_done_twice(db, tenant_a, owner_a):
    await shield.add_entry(db, tenant_id=tenant_a.id, number=CALLER, list_kind="block",
                           reason="", actor_user_id=owner_a.id)
    await db.commit()
    await _screen(db, tenant_a, sid="CAblock")
    event = (await db.execute(select(SpamEvent).where(SpamEvent.call_sid == "CAblock"))).scalar_one()
    await shield.reverse_event(db, tenant_id=tenant_a.id, event_id=event.id, actor_user_id=owner_a.id)
    await db.commit()

    assert (await _screen(db, tenant_a, sid="CAnext")).blocked is False
    with pytest.raises(shield.SpamRefused, match="already reversed"):
        await shield.reverse_event(db, tenant_id=tenant_a.id, event_id=event.id, actor_user_id=owner_a.id)


@pytest.mark.asyncio
async def test_removing_a_block_entry_keeps_history_and_unblocks(db, tenant_a, owner_a):
    entry = await shield.add_entry(db, tenant_id=tenant_a.id, number=CALLER, list_kind="block",
                                   reason="", actor_user_id=owner_a.id)
    await db.commit()
    assert (await _screen(db, tenant_a, sid="CAa")).blocked is True
    await shield.remove_entry(db, tenant_id=tenant_a.id, entry_id=entry.id, actor_user_id=owner_a.id)
    await db.commit()
    assert (await _screen(db, tenant_a, sid="CAb")).blocked is False
    row = await db.get(BlockedCaller, entry.id)
    assert row is not None and row.removed_at is not None  # kept, not deleted


@pytest.mark.asyncio
async def test_another_tenants_block_does_not_apply(db, tenant_a, tenant_b, owner_a):
    await shield.add_entry(db, tenant_id=tenant_a.id, number=CALLER, list_kind="block",
                           reason="", actor_user_id=owner_a.id)
    await db.commit()
    assert (await _screen(db, tenant_b, sid="CAtenantb")).blocked is False


@pytest.mark.asyncio
async def test_a_bad_number_is_refused(db, tenant_a, owner_a):
    with pytest.raises(shield.SpamRefused):
        await shield.add_entry(db, tenant_id=tenant_a.id, number="not-a-number", list_kind="block",
                               reason="", actor_user_id=owner_a.id)


@pytest.mark.asyncio
async def test_webhook_rejects_a_blocked_call_before_any_agent_or_stream(client, db, tenant_a, owner_a, monkeypatch):
    from app.telephony import twilio_handler

    await shield.add_entry(db, tenant_id=tenant_a.id, number=CALLER, list_kind="block",
                           reason="", actor_user_id=owner_a.id)
    await db.commit()

    async def valid(request):
        return True

    async def tenant_for(session, e164):
        return tenant_a

    def must_not_run(*args, **kwargs):
        raise AssertionError("a blocked call must not reach the agent configuration")

    monkeypatch.setattr(twilio_handler, "_verify_twilio", valid)
    monkeypatch.setattr(twilio_handler, "find_tenant_for_called_number", tenant_for)
    monkeypatch.setattr(twilio_handler, "resolve_runtime_config", must_not_run)

    resp = await client.post(
        "/telephony/voice",
        data={"CallSid": "CAwebhook1", "From": CALLER, "To": tenant_a.twilio_number or "+15550000000"},
    )
    assert resp.status_code == 200
    assert "<Reject" in resp.text
    assert "<Stream" not in resp.text and "<Connect" not in resp.text
    calls = (await db.execute(select(Call).where(Call.call_sid == "CAwebhook1"))).scalars().all()
    assert calls == []  # no Call row was created
    events = (await db.execute(select(SpamEvent).where(SpamEvent.call_sid == "CAwebhook1"))).scalars().all()
    assert len(events) == 1 and events[0].decision == "blocked"


# ------------------------------------------------------------------ API ---

@pytest.mark.asyncio
async def test_api_owner_manages_lists_and_reverses_a_block(client, db, owner_a, tenant_a):
    from tests.conftest import auth_headers

    headers = await auth_headers(client, owner_a)
    added = await client.post("/api/spam/entries", json={"phone": CALLER, "list_kind": "block",
                                                         "reason": "robocaller"}, headers=headers)
    assert added.status_code == 201, added.text
    listed = await client.get("/api/spam/entries", headers=headers)
    assert any(row["id"] == added.json()["id"] for row in listed.json())

    await _screen(db, tenant_a, sid="CAapi")
    events = await client.get("/api/spam/events", headers=headers)
    event_id = next(e["id"] for e in events.json() if e["call_sid"] == "CAapi")
    reversed_ = await client.post(f"/api/spam/events/{event_id}/reverse", headers=headers)
    assert reversed_.status_code == 200 and reversed_.json()["reversed"] is True


@pytest.mark.asyncio
async def test_api_refuses_anonymous_agents_and_bad_numbers(client, db, owner_a, agent_a):
    from tests.conftest import auth_headers

    assert (await client.get("/api/spam/entries")).status_code in (401, 403)
    agent_headers = await auth_headers(client, agent_a)
    assert (await client.post("/api/spam/entries", json={"phone": CALLER, "list_kind": "block"},
                              headers=agent_headers)).status_code == 403
    headers = await auth_headers(client, owner_a)
    bad = await client.post("/api/spam/entries", json={"phone": "abc", "list_kind": "block"}, headers=headers)
    assert bad.status_code == 422
