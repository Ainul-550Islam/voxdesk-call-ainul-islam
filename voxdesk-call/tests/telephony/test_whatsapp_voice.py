"""WhatsApp voice calls (P12): addressing, the webhook, and the PSTN refusal.

What this file proves, in the order the product uses it:

1. A Twilio voice webhook whose ``From``/``To`` carry the ``whatsapp:`` scheme
   reaches the tenant that owns the number, creates one ``Call`` with
   ``channel="whatsapp"`` and **bare E.164** numbers, and answers with a media
   ``<Stream>`` — the same agent, over a different channel.
2. The signature is real: the "signed" test disables the dev bypass and computes
   an ``X-Twilio-Signature`` with Twilio's own ``RequestValidator``.
3. A transfer from a WhatsApp call to a public phone number is refused on both
   transfer paths, is recorded on the call, and the caller is offered a callback
   instead — never "connecting you".
4. The agent's prompt says the call is on WhatsApp and forbids promising a
   phone-number transfer.
5. The Senders API integration posts exactly the documented request and refuses
   malformed SIDs / missing credentials instead of pretending.

Everything is deterministic: no network, no Twilio credentials, no real call. The
one thing that cannot be proven here — a real WhatsApp call from a real account —
is listed in the dashboard checklist as a step only the operator can complete.
"""

from __future__ import annotations

import uuid
from types import SimpleNamespace

import pytest
from sqlalchemy import select
from twilio.request_validator import RequestValidator

from app.agent import prompts
from app.core.config import settings
from app.db.models import Call, CallStatus, UserRole
from app.services import whatsapp_calling_service as svc
from app.telephony import transfer_service, whatsapp_voice
from app.telephony.exceptions import TransferError
from app.telephony.transfer import refuse_whatsapp_pstn_transfer
from tests.conftest import auth_headers, make_call, make_tenant, make_user

CALLER = "+8801712345678"


async def tenant_headers(client, db, tenant):
    """An operator of this tenant, logged in — the routes need CALL_WRITE."""
    user = await make_user(db, tenant=tenant, role=UserRole.ADMIN)
    return await auth_headers(client, user)


# ------------------------------------------------------------------ parsing ---


def test_a_whatsapp_address_yields_its_e164_number():
    assert whatsapp_voice.parse_whatsapp_address(f"whatsapp:{CALLER}") == CALLER
    assert whatsapp_voice.parse_whatsapp_address("WHATSAPP:+1 (555) 010-1234") == "+15550101234"


def test_a_plain_number_is_not_a_whatsapp_address():
    assert whatsapp_voice.parse_whatsapp_address(CALLER) is None
    assert whatsapp_voice.parse_whatsapp_address("") is None
    assert whatsapp_voice.parse_whatsapp_address(None) is None


def test_a_whatsapp_address_without_a_dialable_number_is_rejected():
    with pytest.raises(whatsapp_voice.InvalidWhatsAppAddress):
        whatsapp_voice.parse_whatsapp_address("whatsapp:not-a-number")


def test_strip_is_idempotent_and_leaves_plain_numbers_alone():
    assert whatsapp_voice.strip_whatsapp_prefix(f"whatsapp:{CALLER}") == CALLER
    assert whatsapp_voice.strip_whatsapp_prefix(CALLER) == CALLER


def test_channel_detection_prefers_the_stored_channel_then_the_addresses():
    assert whatsapp_voice.is_whatsapp_call(channel="whatsapp")
    assert whatsapp_voice.is_whatsapp_call(from_address=f"whatsapp:{CALLER}")
    assert whatsapp_voice.is_whatsapp_call(to_address=f"whatsapp:{CALLER}")
    assert not whatsapp_voice.is_whatsapp_call(channel="phone", from_address=CALLER)


def test_a_whatsapp_call_may_only_reach_a_softphone_or_sip_target():
    assert whatsapp_voice.allowed_transfer_targets("whatsapp") == frozenset({"softphone", "sip"})
    assert "pstn" in whatsapp_voice.allowed_transfer_targets("phone")
    assert whatsapp_voice.transfer_target_kind("+8801712345678") == "pstn"
    assert whatsapp_voice.transfer_target_kind("client:agent-7") == "softphone"
    assert whatsapp_voice.transfer_target_kind("sip:desk@example.com") == "sip"
    assert whatsapp_voice.transfer_target_kind("104") == "extension"


def test_the_pstn_refusal_is_a_polite_callback_offer_in_both_languages():
    english = whatsapp_voice.pstn_transfer_refusal("en")
    bangla = whatsapp_voice.pstn_transfer_refusal("bn")
    assert "call you right back" in english
    assert "কল" in bangla
    for text in (english, bangla):
        assert "connecting you" not in text.lower()


# ------------------------------------------------------- the voice webhook ---


async def post_voice(client, sid, frm, to, headers=None):
    return await client.post(
        "/telephony/voice",
        data={"CallSid": sid, "From": frm, "To": to},
        headers=headers or {},
    )


@pytest.mark.asyncio
async def test_a_whatsapp_webhook_reaches_the_right_tenant_and_agent(client, db):
    tenant = await make_tenant(db, "WhatsApp Clinic")
    sid = f"CA{uuid.uuid4().hex}"

    resp = await post_voice(
        client, sid, f"whatsapp:{CALLER}", f"whatsapp:{tenant.twilio_number}"
    )

    assert resp.status_code == 200
    assert "Stream" in resp.text, resp.text

    row = (await db.execute(select(Call).where(Call.call_sid == sid))).scalar_one()
    assert row.tenant_id == tenant.id
    assert row.channel == "whatsapp"
    # Bare E.164, so contacts, do-not-call and reporting all match the same
    # human as their phone calls.
    assert row.from_number == CALLER
    assert row.to_number == tenant.twilio_number


@pytest.mark.asyncio
async def test_a_phone_webhook_still_records_the_phone_channel(client, db):
    tenant = await make_tenant(db, "Phone Clinic")
    sid = f"CA{uuid.uuid4().hex}"

    resp = await post_voice(client, sid, "+15559990000", tenant.twilio_number)

    assert resp.status_code == 200
    row = (await db.execute(select(Call).where(Call.call_sid == sid))).scalar_one()
    assert row.channel == "phone"


@pytest.mark.asyncio
async def test_a_malformed_whatsapp_address_answers_forgively_and_creates_no_call(
    client, db, monkeypatch
):
    tenant = await make_tenant(db, "Malformed Clinic")
    sid = f"CA{uuid.uuid4().hex}"

    resp = await post_voice(
        client, sid, "whatsapp:abc", f"whatsapp:{tenant.twilio_number}"
    )

    assert resp.status_code == 200
    assert "could not be connected" in resp.text
    rows = (await db.execute(select(Call).where(Call.call_sid == sid))).scalars().all()
    assert rows == []


@pytest.mark.asyncio
async def test_the_webhook_verifies_a_real_twilio_signature(client, db, monkeypatch):
    """Same payload, this time with verification enabled and a valid signature."""
    tenant = await make_tenant(db, "Signed Clinic")
    sid = f"CA{uuid.uuid4().hex}"
    monkeypatch.setattr(settings, "twilio_skip_webhook_verify", False)
    monkeypatch.setattr(settings, "twilio_auth_token", "test-auth-token")

    params = {
        "CallSid": sid,
        "From": f"whatsapp:{CALLER}",
        "To": f"whatsapp:{tenant.twilio_number}",
    }
    url = "http://test/telephony/voice"
    signature = RequestValidator("test-auth-token").compute_signature(url, params)

    resp = await client.post(
        "/telephony/voice", data=params, headers={"X-Twilio-Signature": signature}
    )
    assert resp.status_code == 200
    assert "Stream" in resp.text

    unsigned = await post_voice(
        client, f"CA{uuid.uuid4().hex}", f"whatsapp:{CALLER}", f"whatsapp:{tenant.twilio_number}"
    )
    assert unsigned.status_code == 403


@pytest.mark.asyncio
async def test_a_browser_call_is_recorded_on_the_web_channel(db):
    """The third value of `calls.channel` — proven through the real writer.

    A browser call already carried `direction='web'` and `from_number='web'`, but
    the channel column is what reporting and the prompt read, so
    `app.telephony.web_call.create_web_call` writes it explicitly. This exercises
    that function, not a hand-built row.
    """
    from app.db.models import Agent, AgentVersion
    from app.telephony.web_call import create_web_call

    tenant = await make_tenant(db, "Web Channel Clinic")
    agent = Agent(
        tenant_id=tenant.id,
        external_key="whatsapp-suite-agent",
        name="Web Agent",
        status="published",
        published_version_number=1,
    )
    db.add(agent)
    await db.flush()
    version = AgentVersion(
        tenant_id=tenant.id,
        agent_id=agent.id,
        version_number=1,
        status="published",
        config_hash="sha256_whatsapp_suite_v1",
        is_active=True,
        config_snapshot={
            "system_prompt": "You are the clinic's voice agent.",
            "stt_provider": "deepgram",
            "tts_provider": "elevenlabs",
            "voice_id": "voice_rachel",
            "llm_model": "gpt-4o-mini",
        },
    )
    db.add(version)
    await db.flush()
    agent.published_version_id = version.id
    await db.commit()

    created = await create_web_call(db, tenant, agent.id)
    row = (
        await db.execute(select(Call).where(Call.call_sid == created["call_sid"]))
    ).scalar_one()

    assert row.channel == "web"
    assert whatsapp_voice.is_whatsapp_call(channel=row.channel) is False


# ------------------------------------------------- the PSTN transfer refusal ---


@pytest.mark.asyncio
async def test_a_whatsapp_call_is_never_bridged_to_a_phone_number(db):
    tenant = await make_tenant(db, "Transfer Clinic")
    tenant.escalation_number = "+15550001111"
    await db.commit()
    call = await make_call(
        db, tenant, channel="whatsapp", status=CallStatus.IN_PROGRESS, escalated=False
    )

    result = await transfer_service.request_transfer(db, tenant, call, reason="wants a human")

    assert result.ok is False
    assert result.error is transfer_service.TransferError.PSTN_NOT_ALLOWED
    assert "right back" in result.message
    assert "connecting you" not in result.message.lower()

    await db.refresh(call)
    assert call.transfer_destination is None
    assert call.transfer_error is not None


@pytest.mark.asyncio
async def test_the_transfer_tool_is_not_offered_when_it_cannot_work(db):
    tenant = await make_tenant(db, "Hidden Tool Clinic")
    tenant.escalation_number = "+15550001111"
    await db.commit()

    whatsapp_call = await make_call(db, tenant, channel="whatsapp", status=CallStatus.IN_PROGRESS)
    phone_call = await make_call(db, tenant, channel="phone", status=CallStatus.IN_PROGRESS)

    assert transfer_service.transfer_available(tenant, whatsapp_call) is False
    assert transfer_service.transfer_available(tenant, phone_call) is True


def test_the_second_transfer_path_applies_the_same_rule():
    session = SimpleNamespace(
        from_number=f"whatsapp:{CALLER}", to_number="whatsapp:+8801999888777"
    )
    with pytest.raises(TransferError) as refused:
        refuse_whatsapp_pstn_transfer(session, "+15550001111")
    assert refused.value.code == "WHATSAPP_PSTN_TRANSFER_REFUSED"

    # A softphone target is allowed on the same call: nothing is raised.
    refuse_whatsapp_pstn_transfer(session, "client:agent-7")

    phone_session = SimpleNamespace(from_number=CALLER, to_number="+8801999888777")
    refuse_whatsapp_pstn_transfer(phone_session, "+15550001111")


# --------------------------------------------------------------- the prompt ---


def test_the_prompt_tells_the_agent_this_is_a_whatsapp_call():
    tenant = SimpleNamespace(
        agent_name="Rumi",
        name="Acme",
        industry="clinic",
        knowledge_base={},
        system_prompt_extra="",
        timezone="Asia/Dhaka",
        business_open=__import__("datetime").time(9, 0),
        business_close=__import__("datetime").time(18, 0),
        appointment_minutes=30,
        language="bn",
    )
    phone_prompt = prompts.build_system_prompt(tenant, "openai", channel="phone")
    wa_prompt = prompts.build_system_prompt(tenant, "openai", channel="whatsapp")

    assert "THIS CALL IS ON WHATSAPP" not in phone_prompt
    assert "THIS CALL IS ON WHATSAPP" in wa_prompt
    assert "NEVER promise to transfer them to an outside phone number" in wa_prompt
    assert prompts.governed_view(tenant, channel="whatsapp")["body"].endswith(
        prompts.PROVIDER_TUNING["openai"]
    )


# ------------------------------------------------------- the Senders API ---


@pytest.fixture()
def senders_transport(monkeypatch):
    """A recording stand-in for the Senders API — no network, no credentials."""
    calls: list[tuple[str, str, dict | None]] = []

    async def transport(method, url, payload):
        calls.append((method, url, payload))
        return 200, {
            "sid": "XE" + "a" * 32,
            "status": "ONLINE",
            "sender_id": "whatsapp:+8801700000000",
            "configuration": {"voice_application_sid": "AP" + "b" * 32},
            "properties": {"messaging_limit": "10K Customers/24hr"},
        }

    monkeypatch.setattr(settings, "twilio_account_sid", "AC" + "c" * 32)
    monkeypatch.setattr(settings, "twilio_auth_token", "token")
    svc.set_transport(transport)
    yield calls
    svc.set_transport(None)


@pytest.mark.asyncio
async def test_the_voice_endpoint_is_set_with_the_documented_request(senders_transport):
    await svc.set_voice_application_sid("XE" + "a" * 32, "AP" + "b" * 32)

    assert senders_transport == [
        (
            "POST",
            "https://messaging.twilio.com/v2/Channels/Senders/XE" + "a" * 32,
            {"configuration": {"voice_application_sid": "AP" + "b" * 32}},
        )
    ]


@pytest.mark.asyncio
async def test_sender_status_is_read_from_the_documented_endpoint(senders_transport):
    view = svc.sender_view(await svc.fetch_sender("XE" + "a" * 32))

    assert senders_transport[0][0] == "GET"
    assert view["status"] == "ONLINE"
    assert view["live"] is True
    assert view["voice_application_sid"] == "AP" + "b" * 32
    assert svc.messaging_limit_reached(view) is True


@pytest.mark.asyncio
async def test_a_malformed_sid_is_refused_before_any_request(senders_transport):
    with pytest.raises(svc.WhatsAppCallingError) as bad_sender:
        await svc.fetch_sender("+8801700000000")
    assert bad_sender.value.code == "invalid_sender_sid"

    with pytest.raises(svc.WhatsAppCallingError) as bad_app:
        await svc.set_voice_application_sid("XE" + "a" * 32, "not-an-app-sid")
    assert bad_app.value.code == "invalid_voice_application_sid"

    assert senders_transport == []


@pytest.mark.asyncio
async def test_the_senders_api_is_not_called_without_credentials(monkeypatch):
    monkeypatch.setattr(settings, "twilio_account_sid", "")
    monkeypatch.setattr(settings, "twilio_auth_token", "")
    with pytest.raises(svc.WhatsAppCallingError) as missing:
        await svc.fetch_sender("XE" + "a" * 32)
    assert missing.value.code == "whatsapp_calling_not_configured"
    assert missing.value.status_code == 503


def test_a_sender_below_the_messaging_limit_is_reported_as_blocking():
    view = {"messaging_limit": "1K Customers/24hr"}
    assert svc.messaging_limit_reached(view) is False
    assert svc.messaging_limit_reached({"messaging_limit": None}) is None


def test_the_manual_checklist_covers_every_step_the_operator_must_do():
    keys = [item["key"] for item in svc.manual_checklist()]
    assert keys == [
        "new_number",
        "twilio_sender",
        "messaging_limit",
        "twiml_app",
        "call_button",
        "first_call",
    ]
    assert all(item["title"] and item["detail"] for item in svc.manual_checklist())


# ------------------------------------------------------------- the API ---


@pytest.mark.asyncio
async def test_the_setup_state_reports_an_incomplete_setup_honestly(client, db):
    tenant = await make_tenant(db, "Setup Clinic")
    headers = await tenant_headers(client, db, tenant)

    resp = await client.get("/api/whatsapp-calling", headers=headers)

    assert resp.status_code == 200
    body = resp.json()
    assert body["sender"] is None
    assert body["can_send_call_button"] is False
    assert [item["key"] for item in body["checklist"]][:3] == [
        "credentials",
        "sender_saved",
        "sender_live",
    ]
    assert body["voice_url"].endswith("/telephony/voice")


@pytest.mark.asyncio
async def test_saving_the_sender_stores_a_number_with_the_whatsapp_capability(client, db):
    tenant = await make_tenant(db, "Sender Clinic")
    headers = await tenant_headers(client, db, tenant)

    resp = await client.put(
        "/api/whatsapp-calling/sender",
        headers=headers,
        json={"e164": "+8801700000000", "sender_sid": "XE" + "a" * 32},
    )

    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["sender"]["e164"] == "+8801700000000"
    assert body["sender"]["capabilities"]["whatsapp"] is True
    assert body["sender"]["whatsapp_address"] == "whatsapp:+8801700000000"

    listed = await svc.sender_row(db, tenant.id)
    assert listed is not None
    assert listed.assigned_use == "whatsapp"


@pytest.mark.asyncio
async def test_the_call_button_is_refused_until_the_setup_is_complete(client, db):
    tenant = await make_tenant(db, "Not Ready Clinic")
    headers = await tenant_headers(client, db, tenant)

    resp = await client.post(
        "/api/whatsapp-calling/call-button",
        headers=headers,
        json={"to_number": CALLER},
    )

    assert resp.status_code == 409
    detail = resp.json()["detail"]
    assert detail["code"] == "whatsapp_calling_not_ready"
    assert "sender_saved" in detail["message"]


@pytest.mark.asyncio
async def test_the_whatsapp_routes_are_not_reachable_without_a_tenant_token(client):
    resp = await client.get("/api/whatsapp-calling")
    assert resp.status_code in (401, 403)


@pytest.mark.asyncio
async def test_the_voice_application_needs_a_saved_sender_first(client, db):
    tenant = await make_tenant(db, "No Sender Clinic")
    headers = await tenant_headers(client, db, tenant)

    resp = await client.post(
        "/api/whatsapp-calling/voice-application",
        headers=headers,
        json={"voice_application_sid": "AP" + "b" * 32},
    )

    assert resp.status_code == 409
    assert resp.json()["detail"]["code"] == "sender_not_saved"
