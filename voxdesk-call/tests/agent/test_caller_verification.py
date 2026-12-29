"""Caller verification, and the sensitive tool it stands in front of.

Two layers are covered:

* :class:`app.agent.tools.caller_verification.CallerVerification` on its own —
  the OTP that only exists as a hash, the expiry, the attempt limit that cannot
  be reset, the known-details check that never echoes the file, and the promise
  that the agent never speaks the secret.
* the real dispatcher — ``FunctionHandlers.dispatch`` — showing that
  ``send_payment_link`` is refused *before* bKash is contacted, and that it only
  runs after a successful verification. The bKash client is a fake, and the SMS
  sender is a fake: no network, no credentials.
"""
from __future__ import annotations

import re
import uuid
from datetime import datetime, timedelta, timezone

import pytest

from app.agent.tools.caller_verification import (
    MAX_ATTEMPTS,
    OTP_TTL_SECONDS,
    CallerVerification,
    KnownDetails,
    VerificationState,
)

pytestmark = pytest.mark.asyncio

ON_FILE = KnownDetails(full_name="Rahima Begum", phone="+8801712345678", date_of_birth="1990-04-02")


class FakeSms:
    """Records what would have been texted, and can be told to fail."""

    def __init__(self, *, deliver: bool = True) -> None:
        self.sent: list[tuple[str, str]] = []
        self.deliver = deliver

    async def __call__(self, to: str, body: str) -> bool:
        self.sent.append((to, body))
        return self.deliver

    def last_code(self) -> str:
        match = re.search(r"code is (\d{6})", self.sent[-1][1])
        assert match is not None, self.sent[-1][1]
        return match.group(1)


def _verification(*, sms: FakeSms | None = None, clock=None, details: KnownDetails = ON_FILE):
    events: list[dict] = []

    async def audit(**detail):
        events.append(detail)

    verifier = CallerVerification(
        call_id="call-1",
        tenant_id="tenant-1",
        caller_number="+8801712345678",
        on_file=details,
        send_sms=sms or FakeSms(),
        audit=audit,
        clock=clock or (lambda: datetime(2026, 12, 27, 9, 0, tzinfo=timezone.utc)),
    )
    return verifier, events


# --------------------------------------------------------------------------- #
# the OTP path
# --------------------------------------------------------------------------- #


async def test_a_code_is_texted_to_the_number_on_file_and_never_spoken() -> None:
    sms = FakeSms()
    verifier, events = _verification(sms=sms)

    outcome = await verifier.start_sms_otp()
    code = sms.last_code()

    assert outcome.ok is True
    assert outcome.state is VerificationState.AWAITING_CODE
    assert outcome.spoke_secret is False
    assert code not in outcome.message, "the agent must never say the code"
    assert "six-digit code" in outcome.message
    # It went to the stored number, not to the caller ID we were handed.
    assert sms.sent[0][0] == ON_FILE.phone
    assert any(event.get("event") == "caller_verification_code_sent" for event in events)


async def test_the_right_code_verifies_and_the_state_sticks() -> None:
    sms = FakeSms()
    verifier, events = _verification(sms=sms)
    await verifier.start_sms_otp()

    outcome = await verifier.submit_code(sms.last_code())

    assert outcome.ok is True
    assert verifier.verified is True
    assert verifier.state is VerificationState.VERIFIED
    assert verifier.require_verified("send_payment_link") is None
    assert any(event.get("event") == "caller_verified" for event in events)


async def test_the_code_is_stored_only_as_a_hash() -> None:
    sms = FakeSms()
    verifier, _ = _verification(sms=sms)
    await verifier.start_sms_otp()
    code = sms.last_code()

    # Nothing on the object is the code, in any field.
    for value in vars(verifier).values():
        assert code not in str(value), "the plaintext code must not be stored"
    assert len(verifier._code_hash) == 64        # sha256 hex


async def test_a_wrong_code_costs_an_attempt_and_says_nothing_useful() -> None:
    sms = FakeSms()
    verifier, _ = _verification(sms=sms)
    await verifier.start_sms_otp()

    outcome = await verifier.submit_code("000000")

    assert outcome.ok is False
    assert outcome.attempts_remaining == MAX_ATTEMPTS - 1
    assert "doesn't match" in outcome.message
    # A single guess, whatever happened: the code cannot be brute-forced in place.
    assert verifier._code_hash == ""


async def test_the_attempt_limit_locks_the_call_and_cannot_be_reset() -> None:
    sms = FakeSms()
    verifier, events = _verification(sms=sms)
    await verifier.start_sms_otp()
    for _ in range(MAX_ATTEMPTS):
        await verifier.submit_code("111111")

    assert verifier.state is VerificationState.LOCKED
    locked = verifier.require_verified("send_payment_link")
    assert locked is not None and locked.attempts_remaining == 0

    # Neither a new code nor a "start over" unlocks it.
    again = await verifier.start_sms_otp()
    assert again.ok is False and again.state is VerificationState.LOCKED
    verifier.reset_for_new_caller_check()
    assert verifier.state is VerificationState.LOCKED
    assert any(event.get("event") == "caller_verification_locked" for event in events)


async def test_a_code_expires_and_a_new_one_can_be_sent_after_the_cooldown() -> None:
    now = [datetime(2026, 12, 27, 9, 0, tzinfo=timezone.utc)]
    sms = FakeSms()
    verifier, _ = _verification(sms=sms, clock=lambda: now[0])
    await verifier.start_sms_otp()
    first_code = sms.last_code()

    # Too soon for a resend: the caller would end up with two live codes.
    blocked = await verifier.start_sms_otp()
    assert blocked.ok is False
    assert len(sms.sent) == 1

    now[0] = now[0] + timedelta(seconds=OTP_TTL_SECONDS + 1)
    expired = await verifier.submit_code(first_code)
    assert expired.ok is False
    assert "expired" in expired.message

    resent = await verifier.start_sms_otp()
    assert resent.ok is True
    assert len(sms.sent) == 2


async def test_a_code_past_its_ttl_is_refused() -> None:
    now = [datetime(2026, 12, 27, 9, 0, tzinfo=timezone.utc)]
    sms = FakeSms()
    verifier, _ = _verification(sms=sms, clock=lambda: now[0])
    await verifier.start_sms_otp()
    code = sms.last_code()

    now[0] = now[0] + timedelta(seconds=OTP_TTL_SECONDS + 1)
    outcome = await verifier.submit_code(code)

    assert outcome.ok is False
    assert "expired" in outcome.message
    assert verifier.verified is False


async def test_a_failed_sms_leaves_the_caller_unverified_not_half_verified() -> None:
    sms = FakeSms(deliver=False)
    verifier, _ = _verification(sms=sms)

    outcome = await verifier.start_sms_otp()

    assert outcome.ok is False
    assert outcome.state is VerificationState.UNVERIFIED
    assert verifier._code_hash == ""
    assert verifier.verified is False


async def test_a_caller_with_no_number_on_file_is_offered_a_callback() -> None:
    verifier, _ = _verification(details=KnownDetails(full_name="Rahima Begum"))

    outcome = await verifier.start_sms_otp()

    assert outcome.ok is False
    assert "call you back" in outcome.message


# --------------------------------------------------------------------------- #
# the known-details path
# --------------------------------------------------------------------------- #


async def test_the_name_and_last_four_verify_a_caller() -> None:
    verifier, _ = _verification()

    ask = await verifier.start_known_details()
    assert ask.ok is True and "full name" in ask.message

    outcome = await verifier.submit_details(full_name="  rahima   BEGUM ", last_four="5678")
    assert outcome.ok is True
    assert verifier.verified is True


async def test_a_wrong_name_or_tail_never_reveals_what_is_on_file() -> None:
    verifier, _ = _verification()
    await verifier.start_known_details()

    outcome = await verifier.submit_details(full_name="Karim Ali", last_four="5678")

    assert outcome.ok is False
    assert "Rahima" not in outcome.message
    assert "5678" not in outcome.message
    assert outcome.attempts_remaining == MAX_ATTEMPTS - 1


async def test_details_cannot_be_submitted_without_asking_first() -> None:
    verifier, _ = _verification()
    outcome = await verifier.submit_details(full_name="Rahima Begum", last_four="5678")
    assert outcome.ok is False
    assert verifier.verified is False


# --------------------------------------------------------------------------- #
# the gate itself
# --------------------------------------------------------------------------- #


async def test_a_non_sensitive_tool_needs_no_verification() -> None:
    verifier, _ = _verification()
    assert verifier.require_verified("answer_question") is None


async def test_the_refusal_explains_both_routes_to_the_caller() -> None:
    verifier, _ = _verification()
    blocked = verifier.require_verified("send_payment_link")
    assert blocked is not None
    assert "text a code" in blocked.message or "code to the number" in blocked.message
    assert blocked.as_tool_result()["outcome"] == "VERIFICATION_REQUIRED"


# --------------------------------------------------------------------------- #
# through the real dispatcher
# --------------------------------------------------------------------------- #


class FakeBkash:
    """Stand-in for :class:`app.trust.payments.BkashClient` — no network."""

    def __init__(self) -> None:
        self.created: list[dict] = []

    async def create_payment(self, *, amount_bdt, invoice_number, payer_reference):
        from app.trust.payments import CreatedPayment

        self.created.append(
            {"amount_bdt": amount_bdt, "invoice_number": invoice_number,
             "payer_reference": payer_reference}
        )
        return CreatedPayment(
            payment_id=f"TR{uuid.uuid4().hex[:10].upper()}",
            checkout_url="https://tokenized.sandbox.bka.sh/pay/abc123",
            raw={"paymentID": "fake", "bkashURL": "https://tokenized.sandbox.bka.sh/pay/abc123"},
        )


async def _handlers(db, tenant_a, fake_bkash, sms: FakeSms):
    from app.agent.functions import FunctionHandlers
    from app.trust import payments as trust_payments
    from tests.acd_support import live_call, production

    environment = await production(db, tenant_a)
    call = await live_call(db, tenant_a, environment)
    handlers = FunctionHandlers(db, tenant_a, call)
    handlers.set_verification_details(ON_FILE)
    # Send SMS through the fake, and create payments through the fake client.
    handlers.verification.send_sms = sms

    real_create = trust_payments.create_intent

    async def create_intent(*args, **kwargs):
        if kwargs.get("client") is None:
            kwargs["client"] = fake_bkash
        return await real_create(*args, **kwargs)

    trust_payments.create_intent = create_intent
    return handlers, trust_payments, real_create


async def test_the_payment_tool_is_refused_before_bkash_is_contacted(
    db, tenant_a, monkeypatch
):
    from app.integrations import notifications

    fake_bkash = FakeBkash()
    sms = FakeSms()
    handlers, _, real_create = await _handlers(db, tenant_a, fake_bkash, sms)
    monkeypatch.setattr(notifications, "send_sms", _rejecting_send_link)

    result = await handlers.dispatch("send_payment_link", {"amount_bdt": 500})

    assert result["ok"] is False
    assert result["outcome"] == "VERIFICATION_REQUIRED"
    assert fake_bkash.created == [], "no payment may be created before verification"
    assert sms.sent == []


async def test_after_verification_the_link_is_sent_and_the_claim_is_limited(
    db, tenant_a, monkeypatch
):
    from app.integrations import notifications

    fake_bkash = FakeBkash()
    sms = FakeSms()
    handlers, _, _ = await _handlers(db, tenant_a, fake_bkash, sms)
    # The real `send_link` composes the body (and its PIN/OTP guard); only the
    # transport is faked, so this exercises the production composition path.
    monkeypatch.setattr(notifications, "send_sms", sms)

    await handlers.dispatch("verify_caller", {"method": "sms_otp"})
    code = sms.last_code()
    verified = await handlers.dispatch("verify_caller", {"method": "submit_code", "code": code})
    assert verified["ok"] is True

    result = await handlers.dispatch("send_payment_link", {"amount_bdt": 1250})

    assert result["ok"] is True, result
    assert result["status"] == "link_sent"
    # "Sent" is all it may claim: settlement comes from the verified webhook.
    assert "isn't complete" in result["message"]
    assert "paid" not in result["message"].lower().replace("payment", "")
    assert fake_bkash.created[0]["amount_bdt"] == 1250.0
    link_texts = [body for _, body in sms.sent if "bKash" in body]
    assert link_texts, sms.sent
    assert sms.sent[-1][0] == ON_FILE.phone
    assert "PIN or OTP" in link_texts[-1]


async def test_a_tool_that_is_not_advertised_cannot_be_dispatched(db, tenant_a, monkeypatch):
    fake_bkash = FakeBkash()
    handlers, _, _ = await _handlers(db, tenant_a, fake_bkash, FakeSms())

    result = await handlers.dispatch("__class__", {})

    assert result["ok"] is False
    assert "Unknown function" in result["message"]


async def _rejecting_send_link(to: str, body: str) -> bool:
    raise AssertionError("no SMS may be sent before verification")


async def test_the_details_come_from_the_lead_on_file(db, tenant_a):
    """Production wiring: no manual injection, the lookup finds the caller."""
    from app.db.models import Lead
    from tests.acd_support import live_call, production

    environment = await production(db, tenant_a)
    call = await live_call(db, tenant_a, environment)
    db.add(
        Lead(
            tenant_id=tenant_a.id,
            environment_id=environment.id,
            phone=call.from_number,
            name="Rahima Begum",
            custom_fields={"date_of_birth": "1990-04-02"},
        )
    )
    await db.flush()

    from app.agent.functions import FunctionHandlers

    handlers = FunctionHandlers(db, tenant_a, call)
    sms = FakeSms()
    handlers.verification.send_sms = sms

    result = await handlers.dispatch("verify_caller", {"method": "sms_otp"})

    assert result["ok"] is True
    assert handlers.verification.on_file.full_name == "Rahima Begum"
    assert handlers.verification.on_file.phone == call.from_number
    assert sms.sent and sms.sent[0][0] == call.from_number


async def test_a_number_with_no_lead_cannot_be_sent_a_code(db, tenant_a):
    from app.agent.functions import FunctionHandlers
    from tests.acd_support import live_call, production

    environment = await production(db, tenant_a)
    call = await live_call(db, tenant_a, environment)
    handlers = FunctionHandlers(db, tenant_a, call)
    handlers.verification.send_sms = FakeSms()

    result = await handlers.dispatch("verify_caller", {"method": "sms_otp"})

    assert result["ok"] is False
    assert "call you back" in result["message"]
