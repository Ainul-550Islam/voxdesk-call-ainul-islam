"""P21: owner digest and ask-your-calls.

Unknown numbers get no call data. A verified owner gets answers only for the business the
number is verified for, and only from fixed queries. A destination must be verified before
it gets a summary. Sends are stubbed; the webhook and job paths are exercised for real.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import pytest
from sqlalchemy import select

from app.db.digest_models import DigestPreference
from app.db.enterprise_models import MessageChannel
from app.db.models import AuditLog, Call, CallDirection, CallStatus
from app.digest import ask_calls, preferences, summaries
from app.telephony.call_state import is_terminal  # noqa: F401  (loads the terminal-state rules)
from app.telephony import phone
from tests.acd_support import production

DHAKA = ZoneInfo("Asia/Dhaka")
NOW = datetime(2026, 12, 27, 10, 0, tzinfo=DHAKA)
OWNER = "+8801712345678"
OWNER_2 = "+8801812345678"


async def _call(db, tenant, env, *, frm, when, direction=CallDirection.INBOUND, status=CallStatus.COMPLETED,
                duration=95.0, summary=None):
    row = Call(
        tenant_id=tenant.id, environment_id=env.id, call_sid=f"CA{frm[-4:]}{when.timestamp():.0f}{len(str(summary))}",
        from_number=frm, to_number=tenant.twilio_number or "+15550000000", status=status,
        started_at=when, duration_seconds=duration, direction=direction, summary=summary,
    )
    db.add(row)
    await db.commit()
    return row


async def _verified(db, tenant, user, *, number=OWNER, channel="sms", enabled=True):
    pref = DigestPreference(
        tenant_id=tenant.id, user_id=user.id, channel=channel, destination=number,
        enabled=enabled, verified=True, verified_at=NOW,
    )
    db.add(pref)
    await db.commit()
    return pref


# ---------------------------------------------------------------- pure ---

def test_summary_uses_only_stored_fields_and_redacts_the_caller():
    call = SimpleNamespace(
        started_at=NOW, duration_seconds=125.0, status=SimpleNamespace(value="completed"),
        from_number="+15551230000", intent=None, booked=False, escalated=False, summary=None,
    )
    text = summaries.build_call_summary(call)
    assert "+15551230000" not in text          # redacted
    assert phone.redact("+15551230000") in text
    assert "2m 5s" in text
    assert "status completed" in text
    assert "Booked" not in text and "Intent" not in text  # nothing invented


def test_summary_includes_the_post_call_summary_when_one_exists():
    call = SimpleNamespace(
        started_at=NOW, duration_seconds=10.0, status=SimpleNamespace(value="completed"),
        from_number="+15551230000", intent="booking", booked=True, escalated=False,
        summary="Caller asked for Friday 4pm.",
    )
    text = summaries.build_call_summary(call)
    assert "Caller asked for Friday 4pm." in text
    assert "Booked." in text
    assert len(text) <= summaries.MAX_SUMMARY_CHARS


@pytest.mark.parametrize(
    ("question", "intent"),
    [
        ("who called today?", "who"),
        ("আজ কে কে ফোন করেছিল?", "who"),
        ("How many calls today", "count"),
        ("আজ কতগুলো কল এসেছে", "count"),
        ("what is the weather", None),
        ("DROP TABLE calls; --", None),  # text is never SQL: it simply matches no intent
    ],
)
def test_questions_map_to_fixed_intents(question, intent):
    assert ask_calls._intent(question) == intent


# ------------------------------------------------------------- answers ---

@pytest.mark.asyncio
async def test_an_unknown_number_gets_no_call_data(db, tenant_a):
    env = await production(db, tenant_a)
    await _call(db, tenant_a, env, frm="+15551230000", when=NOW - timedelta(hours=1))
    result = await ask_calls.answer_owner_text(
        db, from_number="+8801999999999", to_number=tenant_a.twilio_number or "+15550000000",
        body="who called today?", now=NOW,
    )
    assert result.handled is False
    assert result.reply == ""  # the normal inbound path handles the message; nothing is revealed


@pytest.mark.asyncio
async def test_a_verified_owner_gets_todays_callers_and_not_yesterdays(db, tenant_a, owner_a):
    env = await production(db, tenant_a)
    await _verified(db, tenant_a, owner_a)
    await _call(db, tenant_a, env, frm="+15551110000", when=NOW - timedelta(hours=1))
    await _call(db, tenant_a, env, frm="+15551110000", when=NOW - timedelta(hours=2))
    await _call(db, tenant_a, env, frm="+15552220000", when=NOW - timedelta(hours=3))
    await _call(db, tenant_a, env, frm="+15553330000", when=NOW - timedelta(hours=30))  # yesterday
    result = await ask_calls.answer_owner_text(
        db, from_number=OWNER, to_number=tenant_a.twilio_number or "+15550000000",
        body="আজ কে কে ফোন করেছিল?", now=NOW,
    )
    assert result.handled is True
    assert "3 inbound call(s) from 2 number(s)" in result.reply
    assert "+15551110000 (2)" in result.reply
    assert "+15553330000" not in result.reply


@pytest.mark.asyncio
async def test_count_question_counts_only_inbound_calls_today(db, tenant_a, owner_a):
    env = await production(db, tenant_a)
    await _verified(db, tenant_a, owner_a)
    await _call(db, tenant_a, env, frm="+15551110000", when=NOW - timedelta(hours=1))
    await _call(db, tenant_a, env, frm="+15551110000", when=NOW - timedelta(hours=1, minutes=5),
                direction=CallDirection.OUTBOUND)
    result = await ask_calls.answer_owner_text(
        db, from_number=OWNER, to_number=tenant_a.twilio_number or "+15550000000",
        body="how many calls today", now=NOW,
    )
    assert "1 inbound call(s)" in result.reply


@pytest.mark.asyncio
async def test_an_owner_cannot_read_another_businesss_calls(db, tenant_a, tenant_b, owner_a, owner_b):
    env_a = await production(db, tenant_a)
    await _verified(db, tenant_a, owner_a)
    await _call(db, tenant_a, env_a, frm="+15559990000", when=NOW - timedelta(hours=1))
    # The owner texts tenant B's number. Their number is verified only for tenant A.
    result = await ask_calls.answer_owner_text(
        db, from_number=OWNER, to_number="+15550000001", body="who called today?",
        tenant_for_to=tenant_b.id, now=NOW,
    )
    assert result.handled is True
    assert "not linked" in result.reply
    assert "+15559990000" not in result.reply


@pytest.mark.asyncio
async def test_a_number_verified_for_two_businesses_must_say_which_one(db, tenant_a, tenant_b, owner_a, owner_b):
    await _verified(db, tenant_a, owner_a, number=OWNER_2)
    await _verified(db, tenant_b, owner_b, number=OWNER_2)
    result = await ask_calls.answer_owner_text(
        db, from_number=OWNER_2, to_number="+15550000002", body="who called today?", now=NOW,
    )
    assert result.handled is True
    assert "more than one business" in result.reply


@pytest.mark.asyncio
async def test_an_unverified_destination_is_not_treated_as_an_owner(db, tenant_a, owner_a):
    db.add(DigestPreference(tenant_id=tenant_a.id, user_id=owner_a.id, channel="sms",
                            destination=OWNER, enabled=True, verified=False))
    await db.commit()
    result = await ask_calls.answer_owner_text(
        db, from_number=OWNER, to_number="+15550000003", body="who called today?", now=NOW,
    )
    assert result.handled is False


# -------------------------------------------------- verification flow ---

@pytest.mark.asyncio
async def test_verification_code_is_hashed_counted_and_locks_after_too_many_wrong_tries(db, tenant_a, owner_a):
    captured = {}

    async def sender(session, pref, code):
        captured["code"] = code
        return True

    pref, sent = await preferences.add_preference(
        db, tenant_id=tenant_a.id, user_id=owner_a.id, channel="sms", destination=OWNER, sender=sender,
    )
    await db.commit()
    assert sent is True
    assert pref.verify_code_hash != captured["code"]  # only the hash is stored
    assert len(pref.verify_code_hash) == 64

    wrong = "000000" if captured["code"] != "000000" else "111111"
    for _ in range(preferences.MAX_ATTEMPTS):
        with pytest.raises(preferences.PreferenceRefused, match="wrong"):
            await preferences.verify_preference(db, tenant_id=tenant_a.id, user_id=owner_a.id,
                                                pref_id=pref.id, code=wrong)
    with pytest.raises(preferences.PreferenceRefused, match="too many"):
        await preferences.verify_preference(db, tenant_id=tenant_a.id, user_id=owner_a.id,
                                            pref_id=pref.id, code=captured["code"])
    await db.commit()
    assert pref.verified is False


@pytest.mark.asyncio
async def test_correct_code_verifies_and_an_expired_code_does_not(db, tenant_a, owner_a):
    captured = {}

    async def sender(session, pref, code):
        captured["code"] = code
        return True

    pref, _ = await preferences.add_preference(
        db, tenant_id=tenant_a.id, user_id=owner_a.id, channel="email", destination="owner@example.com",
        sender=sender,
    )
    # add_preference stamps the expiry from the real clock, so pin it to a known instant here.
    pref.verify_expires_at = NOW + preferences.CODE_TTL
    await db.commit()
    with pytest.raises(preferences.PreferenceRefused, match="expired"):
        await preferences.verify_preference(
            db, tenant_id=tenant_a.id, user_id=owner_a.id, pref_id=pref.id,
            code=captured["code"], now=NOW + timedelta(days=2),
        )
    verified = await preferences.verify_preference(
        db, tenant_id=tenant_a.id, user_id=owner_a.id, pref_id=pref.id, code=captured["code"], now=NOW,
    )
    await db.commit()
    assert verified.verified is True and verified.enabled is True
    assert verified.verify_code_hash == ""  # the code is discarded once used


@pytest.mark.asyncio
async def test_a_code_that_cannot_be_delivered_leaves_the_destination_unverified(db, tenant_a, owner_a):
    async def failing(session, pref, code):
        raise RuntimeError("provider down")

    pref, sent = await preferences.add_preference(
        db, tenant_id=tenant_a.id, user_id=owner_a.id, channel="sms", destination=OWNER, sender=failing,
    )
    await db.commit()
    assert sent is False
    assert pref.verified is False


@pytest.mark.asyncio
async def test_a_bad_destination_is_refused(db, tenant_a, owner_a):
    with pytest.raises(preferences.PreferenceRefused):
        await preferences.add_preference(db, tenant_id=tenant_a.id, user_id=owner_a.id,
                                         channel="sms", destination="not-a-number")
    with pytest.raises(preferences.PreferenceRefused):
        await preferences.add_preference(db, tenant_id=tenant_a.id, user_id=owner_a.id,
                                         channel="email", destination="nope")


# --------------------------------------------------------- delivery ---

@pytest.mark.asyncio
async def test_only_verified_enabled_destinations_get_the_summary(db, tenant_a, owner_a, monkeypatch):
    from app.auth.identity import email as identity_email

    env = await production(db, tenant_a)
    call = await _call(db, tenant_a, env, frm="+15551110000", when=NOW - timedelta(hours=1))
    await _verified(db, tenant_a, owner_a, number="owner@example.com", channel="email")
    db.add(DigestPreference(tenant_id=tenant_a.id, user_id=owner_a.id, channel="email",
                            destination="unverified@example.com", enabled=True, verified=False))
    db.add(DigestPreference(tenant_id=tenant_a.id, user_id=owner_a.id, channel="email",
                            destination="muted@example.com", enabled=False, verified=True))
    await db.commit()

    sent_to = []

    async def fake_send(message):
        sent_to.append(message.to)
        return SimpleNamespace(delivered=True, transport="log", detail="")

    monkeypatch.setattr(identity_email, "send", fake_send)
    result = await summaries.send_call_digest(db, tenant_id=tenant_a.id, call_id=call.id)
    assert sent_to == ["owner@example.com"]
    assert result["sent"] == 1 and result["failed"] == 0


@pytest.mark.asyncio
async def test_sms_digest_goes_through_the_guarded_sender_and_needs_a_channel(db, tenant_a, owner_a, monkeypatch):
    from app.messaging import sms as sms_module

    env = await production(db, tenant_a)
    call = await _call(db, tenant_a, env, frm="+15551110000", when=NOW - timedelta(hours=1))
    await _verified(db, tenant_a, owner_a)

    # No SMS channel configured for the tenant: nothing is sent, and that is reported.
    none_sent = await summaries.send_call_digest(db, tenant_id=tenant_a.id, call_id=call.id)
    assert none_sent["sent"] == 0 and none_sent["failed"] == 1

    db.add(MessageChannel(tenant_id=tenant_a.id, channel_type="sms", provider="twilio", config={}, is_active=True))
    await db.commit()
    calls = []

    async def fake_guarded(session, *, tenant_id, channel, to_number, message, metadata=None, marketing=False, **_):
        calls.append({"to": to_number, "marketing": marketing, "purpose": (metadata or {}).get("purpose")})
        return {"ok": True}

    monkeypatch.setattr(sms_module, "send_outbound_guarded", fake_guarded)
    sent = await summaries.send_call_digest(db, tenant_id=tenant_a.id, call_id=call.id)
    assert sent["sent"] == 1
    assert calls == [{"to": OWNER, "marketing": False, "purpose": "owner_digest"}]


@pytest.mark.asyncio
async def test_a_finished_call_enqueues_one_digest_job_that_sends_it(db, sessionmaker_, tenant_a, owner_a, monkeypatch):
    from app.jobs.types import JobType
    from app.db.models import DurableJob
    from app.jobs.queue import enqueue  # noqa: F401
    from app.telephony.post_call import enqueue_post_call
    from app.auth.identity import email as identity_email

    env = await production(db, tenant_a)
    await _verified(db, tenant_a, owner_a, number="owner@example.com", channel="email")
    call = await _call(db, tenant_a, env, frm="+15551110000", when=NOW - timedelta(hours=1))
    await enqueue_post_call(db, call)
    await db.commit()
    jobs = (await db.execute(select(DurableJob).where(DurableJob.job_type == JobType.CALL_DIGEST))).scalars().all()
    assert len(jobs) == 1
    assert jobs[0].payload == {"call_id": str(call.id)}
    assert jobs[0].max_attempts == 1  # a retry could send the summary twice

    async def fake_send(message):
        return SimpleNamespace(delivered=True, transport="log", detail="")

    monkeypatch.setattr(identity_email, "send", fake_send)
    from app.digest import jobs as digest_jobs

    monkeypatch.setattr(digest_jobs, "get_sessionmaker", lambda: sessionmaker_)
    result = await digest_jobs.handle_call_digest(SimpleNamespace(tenant_id=tenant_a.id,
                                                                  payload={"call_id": str(call.id)}))
    assert result["sent"] == 1


# ------------------------------------------------------------- API ---

@pytest.mark.asyncio
async def test_api_owner_adds_verifies_and_enables_a_destination(client, db, owner_a, tenant_a, monkeypatch):
    from tests.conftest import auth_headers

    captured = {}

    async def fake_send_code(session, pref, code):
        captured["code"] = code
        return True

    monkeypatch.setattr(preferences, "send_code", fake_send_code)
    headers = await auth_headers(client, owner_a)
    added = await client.post("/api/digest/preferences", json={"channel": "sms", "destination": OWNER},
                              headers=headers)
    assert added.status_code == 201, added.text
    assert added.json()["code_sent"] is True and added.json()["verified"] is False
    pref_id = added.json()["id"]

    wrong = await client.post(f"/api/digest/preferences/{pref_id}/verify",
                              json={"code": "000000" if captured["code"] != "000000" else "111111"},
                              headers=headers)
    assert wrong.status_code == 422

    ok = await client.post(f"/api/digest/preferences/{pref_id}/verify", json={"code": captured["code"]},
                           headers=headers)
    assert ok.status_code == 200 and ok.json()["verified"] is True

    disabled = await client.post(f"/api/digest/preferences/{pref_id}/enabled", json={"enabled": False},
                                 headers=headers)
    assert disabled.status_code == 200 and disabled.json()["enabled"] is False

    audit = (await db.execute(select(AuditLog).where(AuditLog.tenant_id == tenant_a.id))).scalars().all()
    assert any(row.event_type == "digest.verified" for row in audit)


@pytest.mark.asyncio
async def test_api_refuses_anonymous_and_another_owners_destination(client, db, owner_a, owner_b, tenant_a, monkeypatch):
    from tests.conftest import auth_headers

    async def fake_send_code(session, pref, code):
        return True

    monkeypatch.setattr(preferences, "send_code", fake_send_code)
    assert (await client.get("/api/digest/preferences")).status_code in (401, 403)
    headers_a = await auth_headers(client, owner_a)
    headers_b = await auth_headers(client, owner_b)
    added = await client.post("/api/digest/preferences", json={"channel": "sms", "destination": OWNER},
                              headers=headers_a)
    pref_id = added.json()["id"]
    assert (await client.post(f"/api/digest/preferences/{pref_id}/enabled", json={"enabled": True},
                              headers=headers_b)).status_code == 422
    assert (await client.get("/api/digest/preferences", headers=headers_b)).json() == []


# ------------------------------------------------------- inbound SMS ---

@pytest.mark.asyncio
async def test_sms_webhook_answers_a_verified_owner_from_their_calls(client, db, tenant_a, owner_a, monkeypatch):
    from app.messaging import sms as sms_service

    env = await production(db, tenant_a)
    await _verified(db, tenant_a, owner_a)
    await _call(db, tenant_a, env, frm="+15551110000", when=datetime.now(timezone.utc) - timedelta(minutes=5))

    async def valid(request):
        return True

    async def tenant_for(session, e164):
        return tenant_a

    monkeypatch.setattr(sms_service, "verify_twilio_sms_signature", valid)
    import app.telephony.number_provisioning as provisioning
    monkeypatch.setattr(provisioning, "find_tenant_for_called_number", tenant_for)

    resp = await client.post(
        "/api/channels/webhook/sms",
        data={"From": OWNER, "To": tenant_a.twilio_number or "+15550000000", "Body": "who called today?",
              "MessageSid": "SMowner1"},
    )
    assert resp.status_code == 200
    assert "<Message>" in resp.text
    assert "+15551110000" in resp.text
