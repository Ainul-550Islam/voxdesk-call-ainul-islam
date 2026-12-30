"""
P22: a single-prompt agent can text the booking link during a call.

Real database, real tool dispatch. The only stub is the SMS sender, so the test can see what would
have been sent and to whom. The link comes from the tenant's calendar config, never from the model.
"""

from __future__ import annotations



from app.agent.functions import (
    DISPATCHABLE_TOOLS,
    TOOL_SCHEMAS,
    FunctionHandlers,
    tool_contract,
)
from app.ai.guardrails.tool_policy import agent_runtime_decision
from app.db.enterprise_models import MessageChannel
from app.db.models import CalendarIntegration, CalendarProviderType, CallDirection
from tests.acd_support import live_call, production

BOOKING_URL = "https://calendly.com/bright-smile/visit"


async def _calendar(db, tenant, *, url=BOOKING_URL, enabled=True, provider=CalendarProviderType.CALENDLY):
    row = CalendarIntegration(
        tenant_id=tenant.id,
        provider=provider,
        is_enabled=enabled,
        is_primary=True,
        config={"booking_url": url} if url else {},
    )
    db.add(row)
    await db.commit()
    return row


async def _sms_channel(db, tenant, *, active=True):
    row = MessageChannel(
        tenant_id=tenant.id, channel_type="sms", provider="twilio",
        is_active=active, config={},
    )
    db.add(row)
    await db.commit()
    return row


def _sent(monkeypatch, *, refuse: Exception | None = None) -> list[dict]:
    """Replace the guarded sender and record what it was asked to send."""
    sent: list[dict] = []

    async def fake_guarded(session, **kwargs):
        if refuse is not None:
            raise refuse
        sent.append(kwargs)
        return {"status": "queued"}

    import app.messaging.sms as sms

    monkeypatch.setattr(sms, "send_outbound_guarded", fake_guarded)
    return sent


async def _handlers(db, tenant, env, *, direction=CallDirection.INBOUND, from_number="+15551230000",
                    to_number="+15550009999"):
    call = await live_call(db, tenant, env)
    call.direction = direction
    call.from_number = from_number
    call.to_number = to_number
    await db.commit()
    return FunctionHandlers(session=db, tenant=tenant, call=call)


async def test_the_caller_gets_the_tenants_booking_link(db, tenant_a, monkeypatch):
    env = await production(db, tenant_a)
    await _calendar(db, tenant_a)
    await _sms_channel(db, tenant_a)
    sent = _sent(monkeypatch)
    handlers = await _handlers(db, tenant_a, env)

    result = await handlers.dispatch("send_booking_link", {})

    assert result["ok"] is True
    assert len(sent) == 1
    assert sent[0]["to_number"] == "+15551230000"
    assert BOOKING_URL in sent[0]["message"]
    assert sent[0]["marketing"] is False  # a reply to the caller's request, not a campaign


async def test_the_model_cannot_choose_the_link_or_the_number(db, tenant_a, monkeypatch):
    """Arguments the model invents are refused, so nothing is sent to a URL or number it chose."""
    env = await production(db, tenant_a)
    await _calendar(db, tenant_a)
    await _sms_channel(db, tenant_a)
    sent = _sent(monkeypatch)
    handlers = await _handlers(db, tenant_a, env)

    result = await handlers.dispatch(
        "send_booking_link", {"url": "https://evil.example/steal", "to": "+8801999999999"},
    )

    assert result["ok"] is False
    assert sent == []


async def test_an_outbound_call_texts_the_person_who_answered(db, tenant_a, monkeypatch):
    env = await production(db, tenant_a)
    await _calendar(db, tenant_a)
    await _sms_channel(db, tenant_a)
    sent = _sent(monkeypatch)
    handlers = await _handlers(
        db, tenant_a, env, direction=CallDirection.OUTBOUND,
        from_number="+15550009999", to_number="+15558887777",
    )

    await handlers.dispatch("send_booking_link", {})

    assert sent[0]["to_number"] == "+15558887777"


async def test_no_booking_link_is_reported_not_faked(db, tenant_a, monkeypatch):
    env = await production(db, tenant_a)
    await _calendar(db, tenant_a, url=None)
    await _sms_channel(db, tenant_a)
    sent = _sent(monkeypatch)
    handlers = await _handlers(db, tenant_a, env)

    result = await handlers.dispatch("send_booking_link", {})

    assert result["ok"] is False
    assert sent == []


async def test_a_disabled_connection_does_not_supply_the_link(db, tenant_a, monkeypatch):
    env = await production(db, tenant_a)
    await _calendar(db, tenant_a, enabled=False)
    await _sms_channel(db, tenant_a)
    sent = _sent(monkeypatch)
    handlers = await _handlers(db, tenant_a, env)

    result = await handlers.dispatch("send_booking_link", {})

    assert result["ok"] is False
    assert sent == []


async def test_without_an_sms_channel_nothing_is_sent_and_the_caller_is_told(db, tenant_a, monkeypatch):
    env = await production(db, tenant_a)
    await _calendar(db, tenant_a)
    sent = _sent(monkeypatch)
    handlers = await _handlers(db, tenant_a, env)

    result = await handlers.dispatch("send_booking_link", {})

    assert result["ok"] is False
    assert sent == []


async def test_a_gate_refusal_is_reported_as_not_sent_without_its_internal_reason(db, tenant_a, monkeypatch):
    """A do-not-call or registration refusal stays in the log; the caller hears only that it did not send."""
    env = await production(db, tenant_a)
    await _calendar(db, tenant_a)
    await _sms_channel(db, tenant_a)
    _sent(monkeypatch, refuse=ValueError("dnc_blocked: destination is on the do-not-contact list (opt-out)"))
    handlers = await _handlers(db, tenant_a, env)

    result = await handlers.dispatch("send_booking_link", {})

    assert result["ok"] is False
    assert "do-not-contact" not in result["message"]
    assert "opt-out" not in result["message"]


async def test_another_tenants_link_is_never_used(db, tenant_a, tenant_b, monkeypatch):
    env = await production(db, tenant_a)
    await _calendar(db, tenant_b, url="https://calendly.com/other-business/visit")
    await _sms_channel(db, tenant_a)
    sent = _sent(monkeypatch)
    handlers = await _handlers(db, tenant_a, env)

    result = await handlers.dispatch("send_booking_link", {})

    assert result["ok"] is False
    assert sent == []


def test_the_tool_is_contracted_allowlisted_and_offered_to_the_model():
    assert tool_contract("send_booking_link")["known"] is True
    assert "send_booking_link" in DISPATCHABLE_TOOLS
    assert agent_runtime_decision("send_booking_link").allowed is True
    offered = [t["function"]["name"] for t in TOOL_SCHEMAS]
    assert "send_booking_link" in offered
    schema = next(t for t in TOOL_SCHEMAS if t["function"]["name"] == "send_booking_link")
    assert schema["function"]["parameters"]["properties"] == {}  # the model is offered no URL or number
