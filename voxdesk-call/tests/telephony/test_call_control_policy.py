# File: tests/telephony/test_call_control_policy.py — L3: what may join a live call
"""Transfer, IVR, warm conference, takeover and recording, each asked the same question.

L3's premise is that these five surfaces had each grown their own answer to "may
this happen on this call". Two of those answers were wrong in ways that only show
up on a phone line:

* **A recording-enabled call could be bridged without anybody telling the caller.**
  `initiate_warm_transfer` put the caller on hold and dialled a human;
  `complete_warm_transfer` joined them; `takeover` patched a supervisor in. None of
  them looked at the `recording_consents` table, and nothing wrote to it on the
  voice path — so the table could not have answered even if they had.
* **A supervisor takeover silently started recording.** `record` defaulted to
  `True`, so joining an unrecorded, undisclosed call began recording it — the
  supervisor's own voice included.

The rule this file pins down, once per surface:

    recording off                  -> the bridge is allowed, and nothing is written
    witness present                -> allowed (granted / not_required / disclosed)
    the disclosure was said        -> allowed, and the witness is written down
    none of the above              -> refused, with a reason, and nothing dialled

"Recording off" is the switch that keeps every existing tenant working; "refused"
is what makes the rule real. The tests are grouped by surface because the whole
point of L3 is that the answer must not depend on which door you came through.

Deliberate scope note: the *cold* transfer path (`request_transfer`) still sets
`record=` on the transferred leg from `tenant.record_calls` — see the report's
"not verified" section. L3's gate covers the bridges that put two humans on one
line: warm conference and takeover.
"""

from __future__ import annotations

import uuid

import pytest
from sqlalchemy import select

import app.db.models  # noqa: F401
from app.db.models import Call, CallStatus, Speaker, Turn, TransferState
from app.db.telephony_models import TelephonyCountryPolicy
from app.telephony import consent, ivr, takeover as takeover_mod
from app.telephony.recording import CallRecording, start_recording_if_enabled
from app.telephony.recording_policy import save as save_recording_policy
from app.telephony.takeover import BridgeConsentRequired
from app.telephony.transfer_service import (
    TransferError,
    bridge_allowed,
    complete_warm_transfer,
    initiate_warm_transfer,
)
from tests.conftest import make_call, make_tenant

#: The sentence the tenant configured for this file. Long enough to pass the
#: "is this really a disclosure?" length guard.
DISCLOSURE = "This call may be recorded for quality and training purposes."


# --------------------------------------------------------------- fixtures ---


class RecordingAdapter:
    """A provider adapter that records what it was asked to do, in order."""

    name = "fake"
    supports_takeover = True

    def __init__(self) -> None:
        self.hold_calls: list[dict] = []
        self.dial_calls: list[dict] = []
        self.bridge_calls: list[dict] = []
        self.takeover_calls: list[dict] = []
        self.takeover_fails = False

    async def place_in_conference_hold(self, external_id, conference_name):
        self.hold_calls.append({"external_id": external_id, "conference": conference_name})
        return {"twiml": "<Response/>", "status": "held"}

    async def dial_warm_transfer_target(self, **kwargs):
        self.dial_calls.append(kwargs)
        return {"twiml": "<Response/>", "target_call_sid": "CA_target"}

    async def complete_conference_bridge(self, *, external_id, conference_name):
        self.bridge_calls.append({"external_id": external_id, "conference": conference_name})
        return {"status": "bridged"}

    async def bridge_to(self, external_id, destination, **kwargs):
        self.takeover_calls.append({"external_id": external_id, "destination": destination, **kwargs})
        if self.takeover_fails:
            raise RuntimeError("provider said no")

        class _Result:
            details = {"twiml": "<Response/>"}

        return _Result()


async def _call(db, tenant, *, record_calls: bool = False, **overrides) -> Call:
    tenant.record_calls = record_calls
    await db.commit()
    call = await make_call(db, tenant, status=CallStatus.IN_PROGRESS, **overrides)
    return call


async def _say(db, call, text: str, *, speaker=Speaker.ASSISTANT) -> None:
    db.add(Turn(call_id=call.id, speaker=speaker, text=text))
    await db.commit()


async def _grant(db, tenant, call, *, state: str = "granted") -> None:
    await consent.record(
        db,
        tenant_id=tenant.id,
        call_id=call.id,
        jurisdiction="one_party",
        state=state,
        source="test",
    )
    await db.commit()


# ---------------------------------------------------------- consent ledger ---


def test_disclosed_is_a_state_but_telling_is_not_consenting():
    assert "disclosed" in consent.STATES
    # Told, not asked: capture still needs a grant under a two-party rule.
    assert consent.evaluate("two_party", "disclosed").allowed is False
    assert consent.evaluate("one_party", "disclosed").allowed is True
    assert "disclosed" in consent.BRIDGE_WITNESS_STATES


async def test_record_disclosure_writes_a_distinct_fact(db):
    tenant = await make_tenant(db, "Ledger Clinic")
    call = await _call(db, tenant)

    row = await consent.record_disclosure(
        db, tenant_id=tenant.id, call_id=call.id, jurisdiction="two_party"
    )
    await db.commit()

    assert row.state == "disclosed"
    assert row.requirement == "required"  # two_party is a real requirement
    assert row.source == "disclosure_played"
    assert row.as_dict()["legal_certification"] is False


async def test_the_witness_is_the_newest_row_for_that_call_only(db):
    tenant = await make_tenant(db, "Ledger Clinic")
    first = await _call(db, tenant)
    second = await _call(db, tenant)
    await _grant(db, tenant, first)
    await _grant(db, tenant, second, state="denied")

    witness_first = await consent.witness_for_call(db, first.id)
    witness_second = await consent.witness_for_call(db, second.id)
    other = await consent.witness_for_call(db, uuid.uuid4())

    assert witness_first is not None and witness_first.state == "granted"
    assert witness_second is not None and witness_second.state == "denied"
    assert other is None


# ------------------------------------------------------------- bridge rule ---


async def test_a_recorded_call_nobody_disclosed_cannot_be_bridged(db):
    tenant = await make_tenant(db, "Undisclosed Clinic")
    call = await _call(db, tenant, record_calls=True)

    allowed, reason = await bridge_allowed(db, tenant, call)

    assert allowed is False
    assert reason == "disclosure_not_played"
    assert (await db.execute(select(consent.RecordingConsent))).scalars().all() == []


async def test_recording_off_allows_the_bridge_and_writes_nothing(db):
    tenant = await make_tenant(db, "Silent Clinic")
    call = await _call(db, tenant, record_calls=False)

    allowed, reason = await bridge_allowed(db, tenant, call)

    assert (allowed, reason) == (True, "recording_off")
    assert (await db.execute(select(consent.RecordingConsent))).scalars().all() == []


async def test_an_active_recording_row_counts_even_when_the_tenant_flag_is_off(db):
    """Recording is a fact about the call, not only about the tenant column."""
    tenant = await make_tenant(db, "Row Clinic")
    call = await _call(db, tenant, record_calls=False)
    db.add(
        CallRecording(
            tenant_id=tenant.id, call_id=call.id, provider="twilio", state="recording"
        )
    )
    await db.commit()

    allowed, reason = await bridge_allowed(db, tenant, call)

    assert (allowed, reason) == (False, "disclosure_not_played")


async def test_a_granted_witness_allows_the_bridge(db):
    tenant = await make_tenant(db, "Granted Clinic")
    call = await _call(db, tenant, record_calls=True)
    await _grant(db, tenant, call)

    assert await bridge_allowed(db, tenant, call) == (True, "granted")


async def test_a_denial_refuses_the_bridge(db):
    tenant = await make_tenant(db, "Denied Clinic")
    call = await _call(db, tenant, record_calls=True)
    await _grant(db, tenant, call, state="denied")

    assert await bridge_allowed(db, tenant, call) == (False, "consent_denied")


async def test_a_disclosure_in_the_transcript_is_evidence_and_is_written_down(db):
    tenant = await make_tenant(db, "Spoken Clinic")
    tenant.recording_disclaimer = DISCLOSURE
    call = await _call(db, tenant, record_calls=True)
    await _say(db, call, f"Hello! {DISCLOSURE} How can I help?")

    allowed, reason = await bridge_allowed(db, tenant, call)
    await db.commit()

    assert (allowed, reason) == (True, "disclosure_heard")
    row = await consent.witness_for_call(db, call.id)
    assert row is not None
    assert row.state == "disclosed"
    assert row.source == "transcript_disclosure"


async def test_the_caller_saying_it_is_not_the_agent_disclosing_it(db):
    tenant = await make_tenant(db, "Wrong Speaker Clinic")
    tenant.recording_disclaimer = DISCLOSURE
    call = await _call(db, tenant, record_calls=True)
    await _say(db, call, DISCLOSURE, speaker=Speaker.USER)

    assert await bridge_allowed(db, tenant, call) == (False, "disclosure_not_played")


async def test_a_sentence_too_short_to_be_a_disclosure_is_never_evidence(db):
    tenant = await make_tenant(db, "Terse Clinic")
    tenant.recording_disclaimer = "Recorded."
    call = await _call(db, tenant, record_calls=True)
    await _say(db, call, "Recorded.")

    assert await bridge_allowed(db, tenant, call) == (False, "disclosure_not_played")


# ------------------------------------------------------------ warm transfer ---


async def test_an_undisclosed_call_never_dials_the_human(db):
    tenant = await make_tenant(db, "Warm Refused Clinic")
    tenant.escalation_number = "+14155550199"
    call = await _call(db, tenant, record_calls=True)
    adapter = RecordingAdapter()

    result = await initiate_warm_transfer(
        db, tenant=tenant, call=call, telephony_adapter=adapter
    )

    assert result["ok"] is False
    assert result["error"] == TransferError.CONSENT_REQUIRED.value
    assert result["reason"] == "disclosure_not_played"
    assert adapter.hold_calls == []
    assert adapter.dial_calls == []
    await db.refresh(call)
    assert call.transfer_error == "consent_required"
    assert call.status == CallStatus.IN_PROGRESS  # the caller is still on the line
    assert call.transfer_state == TransferState.FAILED  # and the attempt is on record


async def test_a_disclosed_call_is_briefed_and_held(db):
    tenant = await make_tenant(db, "Warm Allowed Clinic")
    tenant.escalation_number = "+14155550199"
    call = await _call(db, tenant, record_calls=True)
    await _grant(db, tenant, call)
    adapter = RecordingAdapter()

    result = await initiate_warm_transfer(
        db,
        tenant=tenant,
        call=call,
        reason="billing escalation",
        telephony_adapter=adapter,
    )

    assert result["ok"] is True
    assert result["caller_hold"] is True
    assert "billing escalation" in result["briefing_text"]
    assert len(adapter.hold_calls) == 1
    assert len(adapter.dial_calls) == 1


async def test_the_bridge_itself_re_checks_because_state_changes_between_requests(db):
    """The two warm-transfer calls are separate requests and a tenant can change in between."""
    tenant = await make_tenant(db, "Late Disclosure Clinic")
    tenant.escalation_number = "+14155550199"
    call = await _call(db, tenant, record_calls=False)
    adapter = RecordingAdapter()
    initiated = await initiate_warm_transfer(
        db, tenant=tenant, call=call, telephony_adapter=adapter
    )
    assert initiated["ok"] is True

    # Recording is switched on, and nobody has told the caller yet.
    tenant.record_calls = True
    await db.commit()

    bridged = await complete_warm_transfer(db, call=call, telephony_adapter=adapter)

    assert bridged["ok"] is False
    assert bridged["error"] == TransferError.CONSENT_REQUIRED.value
    assert bridged["caller_hold"] is True  # still on hold, not silently bridged
    assert adapter.bridge_calls == []
    await db.refresh(call)
    assert (call.transfer_context or {})["warm_transfer"]["status"] == "bridge_refused"


async def test_the_bridge_goes_through_once_a_witness_exists(db):
    tenant = await make_tenant(db, "Bridge Clinic")
    tenant.escalation_number = "+14155550199"
    call = await _call(db, tenant, record_calls=True)
    await _grant(db, tenant, call)
    adapter = RecordingAdapter()
    await initiate_warm_transfer(db, tenant=tenant, call=call, telephony_adapter=adapter)

    bridged = await complete_warm_transfer(db, call=call, telephony_adapter=adapter)

    assert bridged["ok"] is True
    assert bridged["status"] == "bridged"
    assert len(adapter.bridge_calls) == 1


async def test_a_warm_transfer_to_a_denied_country_is_refused_before_dialling(db):
    """The cold path has had this check since PART 13; the warm path did not."""
    tenant = await make_tenant(db, "Country Clinic")
    tenant.escalation_number = "+14155550199"
    call = await _call(db, tenant, record_calls=False)
    db.add(
        TelephonyCountryPolicy(
            tenant_id=tenant.id, scope="tenant", country="US", action="deny",
            reason="carrier compliance block",
        )
    )
    await db.commit()
    adapter = RecordingAdapter()

    result = await initiate_warm_transfer(
        db, tenant=tenant, call=call, telephony_adapter=adapter
    )

    assert result["ok"] is False
    assert result["error"] == TransferError.COUNTRY_NOT_ALLOWED.value
    assert adapter.hold_calls == []
    assert adapter.dial_calls == []


# ---------------------------------------------------------------- takeover ---


async def _supervisor_call(db, tenant):
    call = await make_call(db, tenant, status=CallStatus.IN_PROGRESS)
    await db.commit()
    await db.refresh(call)
    return call


async def test_takeover_does_not_start_recording_a_call_that_was_not_recorded(db):
    tenant = await make_tenant(db, "Continuity Clinic")
    call = await _supervisor_call(db, tenant)
    adapter = RecordingAdapter()

    result = await takeover_mod.takeover(
        call, "+14155550199", session=db, tenant=tenant, adapter=adapter
    )

    assert result.ok is True
    assert result.recording_continuity is False
    assert adapter.takeover_calls[0]["record"] is False


async def test_takeover_on_a_recorded_undisclosed_call_is_refused(db):
    tenant = await make_tenant(db, "Takeover Refused Clinic")
    tenant.record_calls = True
    call = await _supervisor_call(db, tenant)
    adapter = RecordingAdapter()

    with pytest.raises(BridgeConsentRequired) as excinfo:
        await takeover_mod.takeover(
            call, "+14155550199", session=db, tenant=tenant, adapter=adapter
        )

    assert excinfo.value.reason == "disclosure_not_played"
    assert adapter.takeover_calls == []
    await db.refresh(call)
    assert takeover_mod.is_takeover_pending(call) is False
    assert call.transfer_state == TransferState.NONE


async def test_takeover_goes_through_on_a_disclosed_recorded_call(db):
    tenant = await make_tenant(db, "Takeover Allowed Clinic")
    tenant.record_calls = True
    call = await _supervisor_call(db, tenant)
    await _grant(db, tenant, call)
    adapter = RecordingAdapter()

    result = await takeover_mod.takeover(
        call, "+14155550199", session=db, tenant=tenant, adapter=adapter
    )

    assert result.ok is True
    assert result.recording_continuity is True
    assert adapter.takeover_calls[0]["record"] is True


async def test_an_operator_who_says_do_not_record_needs_no_disclosure(db):
    """`record=False` is the operator asserting nothing new is captured."""
    tenant = await make_tenant(db, "No Record Clinic")
    tenant.record_calls = True
    call = await _supervisor_call(db, tenant)
    adapter = RecordingAdapter()

    result = await takeover_mod.takeover(
        call, "+14155550199", session=db, tenant=tenant, adapter=adapter, record=False
    )

    assert result.ok is True
    assert result.recording_continuity is False


async def test_takeover_without_a_session_refuses_rather_than_assuming(db):
    """With no session there is nowhere to look for a witness, so there is no pass."""
    tenant = await make_tenant(db, "No Session Clinic")
    tenant.record_calls = True
    call = await _supervisor_call(db, tenant)

    with pytest.raises(BridgeConsentRequired) as excinfo:
        await takeover_mod.takeover(call, "+14155550199", session=None, tenant=tenant, record=True)

    assert excinfo.value.reason == "disclosure_not_played"


# --------------------------------------------------------------------- ivr ---


def test_a_transfer_target_must_be_dialable():
    assert ivr.check_transfer_target("+14155550199") == ""
    assert ivr.check_transfer_target("sip:ops@example.com") == ""
    assert ivr.check_transfer_target("{escalation_number}") == ""  # resolved at render time
    assert ivr.check_transfer_target("") == "empty"
    assert ivr.check_transfer_target("ext-42") != ""


def test_validate_flow_names_the_node_with_the_unusable_target():
    flow = {
        "start": "menu",
        "nodes": {
            "menu": {"say": "Hello", "gather": {"1": "human"}, "timeout_goto": "ai"},
            "human": {"say": "One moment", "transfer": "call-the-office"},
            "ai": {"ai": True},
        },
    }

    problems = ivr.validate_flow(flow)

    assert any("node 'human'" in problem and "call-the-office" in problem for problem in problems)


def test_a_placeholder_target_is_not_a_validation_problem():
    flow = {
        "start": "menu",
        "nodes": {
            "menu": {"gather": {"1": "human"}, "timeout_goto": "ai"},
            "human": {"transfer": "{escalation_number}"},
            "ai": {"ai": True},
        },
    }

    assert ivr.validate_flow(flow) == []


class _Tenant:
    name = "IVR Clinic"
    agent_name = "Ayesha"
    escalation_number = "+14155550199"
    business_open = business_close = None

    def __init__(self) -> None:
        from datetime import time

        self.business_open = time(9, 0)
        self.business_close = time(17, 0)


def _flow_with_transfer(target: str) -> dict:
    return {
        "start": "menu",
        "nodes": {
            "menu": {"say": "Press 1", "gather": {"1": "human"}, "timeout_goto": "ai"},
            "human": {"say": "One moment", "transfer": target},
            "ai": {"ai": True},
        },
    }


def test_a_bad_target_falls_through_to_voicemail_instead_of_the_carrier():
    rendered = ivr.render_node(
        _flow_with_transfer("call-the-office"), "human", _Tenant(), ws_url="wss://x/ws"
    )

    assert "<Dial" not in rendered
    assert "<Record" in rendered
    assert "No one is available" in rendered


def test_a_good_target_is_dialled():
    rendered = ivr.render_node(
        _flow_with_transfer("+14155550199"), "human", _Tenant(), ws_url="wss://x/ws"
    )

    assert "<Dial" in rendered
    assert "+14155550199" in rendered


async def test_the_ivr_step_hands_back_to_the_ai_when_the_menu_is_switched_off(db, monkeypatch):
    """`/voice` checked `ivr_enabled`; `/ivr` did not, so a disabled menu kept running."""
    from app.telephony import twilio_handler

    tenant = await make_tenant(db, "Switched Off Clinic")
    tenant.ivr_enabled = False
    tenant.ivr_flow = _flow_with_transfer("+14155550199")
    await db.commit()
    call = await make_call(db, tenant, status=CallStatus.IN_PROGRESS, call_sid="CA_IVR_OFF_1")
    await db.commit()

    async def _ok(request):
        return True

    monkeypatch.setattr(twilio_handler, "_verify_twilio", _ok)

    response = await twilio_handler.ivr_step(
        request=None,
        node="menu",
        To=tenant.twilio_number,
        CallSid=call.call_sid,
        Digits="1",
        session=db,
    )

    assert "<Stream" in response.body.decode()
    assert "<Dial" not in response.body.decode()


# ---------------------------------------------------------------- recording ---


async def test_starting_a_recording_writes_down_what_is_actually_known(db):
    tenant = await make_tenant(db, "Recording Ledger Clinic")
    call = await make_call(db, tenant, status=CallStatus.IN_PROGRESS)
    await save_recording_policy(db, tenant, enabled=True, consent_mode="one_party")
    await db.commit()

    row = await start_recording_if_enabled(db, call)
    await db.commit()

    assert row is not None
    witness = await consent.witness_for_call(db, call.id)
    assert witness is not None
    assert witness.state == "unknown"  # what the caller told us: nothing yet
    assert witness.source == "recording_start"


async def test_a_two_party_policy_refuses_a_recording_with_no_captured_consent(db):
    """The old default was `consent_state="granted"`, which asserted a consent nobody took."""
    tenant = await make_tenant(db, "Two Party Clinic")
    call = await make_call(db, tenant, status=CallStatus.IN_PROGRESS)
    await save_recording_policy(db, tenant, enabled=True, consent_mode="two_party")
    await db.commit()

    from app.tenancy.isolation import Forbidden

    with pytest.raises(Forbidden):
        await start_recording_if_enabled(db, call)


async def test_the_same_state_twice_is_one_ledger_row(db):
    tenant = await make_tenant(db, "Tidy Ledger Clinic")
    call = await make_call(db, tenant, status=CallStatus.IN_PROGRESS)
    await save_recording_policy(db, tenant, enabled=True, consent_mode="one_party")
    await db.commit()

    await start_recording_if_enabled(db, call)
    await start_recording_if_enabled(db, call)
    await db.commit()

    rows = (
        (await db.execute(select(consent.RecordingConsent).where(consent.RecordingConsent.call_id == call.id)))
        .scalars()
        .all()
    )
    assert len(rows) == 1
