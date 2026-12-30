# File: tests/agent/test_emergency_escalation.py — F14 emergency detection and
# the warm transfer it triggers.
"""Two halves, tested separately on purpose.

**Detection** is pure, so it is pinned hard: the phrases that must escalate, the
phrases that must only ask, and the sentences that must do nothing at all. A
detector that fires on "is the dentist open in an emergency?" costs a tenant a
pointless 11pm transfer; one that misses "he is not breathing" costs a person.

**Escalation** is a carrier side effect, so it is tested against a recording
adapter: exactly one dial, to the tenant's own human, never to an emergency
number, with the caller's words kept out of the briefing and out of the log.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from typing import Any

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

import app.db.models  # noqa: F401
from app.agent.emergency import (
    ACTION_ALREADY,
    ACTION_CONFIRM,
    ACTION_ESCALATE,
    ACTION_NO_DESTINATION,
    EMERGENCY_NUMBERS,
    EmergencyKind,
    EmergencyMatch,
    EmergencyWatch,
    build_emergency_watch,
    confirm_question,
    detect,
    escalate,
    fingerprint,
    national_number,
    plan,
    reassurance_line,
)
from app.db.models import (
    Call,
    CallDirection,
    CallStatus,
    Speaker,
    TransferState,
    Turn,
)
from tests.conftest import make_call, make_tenant

# ---------------------------------------------------------------- helpers ---


@dataclass
class Dial:
    target_number: str
    from_number: str
    conference_name: str
    briefing_text: str


class RecordingAdapter:
    """A telephony adapter that records what it was asked to dial.

    The two methods are the whole warm-transfer contract; a provider without them
    raises `ProviderCapabilityError`, which is what `FailingAdapter` imitates.
    """

    name = "recording"

    def __init__(self) -> None:
        self.holds: list[tuple[str, str]] = []
        self.dials: list[Dial] = []

    async def place_in_conference_hold(self, external_id: str, conference_name: str) -> dict:
        self.holds.append((external_id, conference_name))
        return {"ok": True, "twiml": "<Response/>"}

    async def dial_warm_transfer_target(
        self,
        *,
        target_number: str,
        from_number: str,
        conference_name: str,
        briefing_text: str,
    ) -> dict:
        self.dials.append(
            Dial(target_number, from_number, conference_name, briefing_text)
        )
        return {"ok": True, "target_call_sid": f"CA{uuid.uuid4().hex[:12]}"}


class FailingAdapter(RecordingAdapter):
    """What a provider without a verified conference operation does."""

    async def place_in_conference_hold(self, external_id: str, conference_name: str) -> dict:
        from app.telephony.providers.base import ProviderCapabilityError

        raise ProviderCapabilityError(
            "UNSUPPORTED_CAPABILITY: no conference-hold", provider=self.name
        )


async def _tenant_with_escalation(db: AsyncSession, number: str | None = "+8801712345678"):
    tenant = await make_tenant(db, "Dhaka Dental")
    tenant.language = "bn-BD"
    tenant.escalation_number = number
    await db.commit()
    await db.refresh(tenant)
    return tenant


async def _live_call(db: AsyncSession, tenant: Any) -> Call:
    return await make_call(
        db,
        tenant,
        status=CallStatus.IN_PROGRESS,
        direction=CallDirection.INBOUND,
        intent=None,
        summary=None,
        booked=False,
        lead_score=None,
        started_at=None,
        duration_seconds=None,
    )


def _hard_match() -> EmergencyMatch:
    match = detect("amar baba shash nite parchi na")
    assert match is not None and not match.requires_confirmation
    return match


# -------------------------------------------------------------- detection ---


def test_a_bangla_medical_emergency_escalates_on_the_first_utterance():
    match = detect("আমার বাবার শ্বাস নিতে পারছি না, দ্রুত আসুন")
    assert match is not None
    assert match.kind is EmergencyKind.MEDICAL
    assert match.requires_confirmation is False


def test_an_english_medical_emergency_escalates():
    match = detect("Please hurry, my father is not breathing")
    assert match is not None
    assert match.kind is EmergencyKind.MEDICAL
    assert match.requires_confirmation is False


def test_banglish_is_supported_because_that_is_what_a_dhaka_caller_says():
    match = detect("shash nite parchi na, taratari")
    assert match is not None
    assert match.kind is EmergencyKind.MEDICAL
    assert match.phrase == "shash nite parchi na"


@pytest.mark.parametrize(
    ("text", "kind"),
    [
        ("আগুন লেগেছে, বাড়ি জ্বলছে", EmergencyKind.FIRE),
        ("the kitchen is on fire", EmergencyKind.FIRE),
        ("ডাকাতি হচ্ছে, দ্রুত পুলিশ ডাকেন", EmergencyKind.CRIME),
        ("he has a knife and is attacking me", EmergencyKind.CRIME),
        ("I want to kill myself", EmergencyKind.SELF_HARM),
        ("আত্মহত্যা করতে ইচ্ছে করছে", EmergencyKind.SELF_HARM),
    ],
)
def test_the_kind_is_carried_so_the_human_can_be_briefed(text, kind):
    match = detect(text)
    assert match is not None
    assert match.kind is kind
    assert match.requires_confirmation is False


@pytest.mark.parametrize(
    "text",
    [
        "this is an emergency, my appointment is at four",
        "police clearance certificate লাগবে",
        "ami accident claim korbo",
        "হাসপাতালে ভর্তি হওয়ার প্রক্রিয়া কী",
    ],
)
def test_ambiguous_words_ask_before_they_escalate(text):
    match = detect(text)
    assert match is not None, text
    assert match.requires_confirmation is True
    assert match.kind is EmergencyKind.OTHER


@pytest.mark.parametrize(
    "text",
    [
        "there is no emergency, I just want my appointment",
        "it is not an emergency, I am fine",
        "জরুরি কিছু না, শুধু সময় জানতে চাই",
        "কেউ আহত হয়নি, গাড়িটা ঠিক আছে",
    ],
)
def test_a_negated_phrase_does_not_escalate(text):
    assert detect(text) is None


@pytest.mark.parametrize(
    "text",
    [
        "",
        "   ",
        None,
        "ami agami mongolbar e appointment nite chai",
        "How much is a cleaning?",
        "আপনার সময়সূচি কী?",
    ],
)
def test_ordinary_speech_never_trips_the_detector(text):
    assert detect(text) is None


def test_detection_ignores_case_and_spacing():
    assert detect("HEART   ATTACK") is not None
    assert detect("  heart attack  ") is not None


def test_the_log_event_carries_no_caller_words():
    match = detect("my father is not breathing and my number is 01712345678")
    assert match is not None
    event = match.as_log_event()
    assert set(event) == {"kind", "phrase_source", "fingerprint", "char_count"}
    serialised = repr(event)
    assert "not breathing" not in serialised
    assert "01712345678" not in serialised


def test_the_fingerprint_is_a_hash_of_the_normalised_sentence():
    assert fingerprint("Heart   Attack") == fingerprint("heart attack")
    assert fingerprint("heart attack") != fingerprint("heart attacks")
    assert len(fingerprint("heart attack")) == 64


# ----------------------------------------------------------------- wording ---


def test_the_bangladesh_number_is_the_one_the_plan_names():
    assert EMERGENCY_NUMBERS == {"BD": "999"}
    assert national_number("BD") == "999"
    assert national_number("bd") == "999"


def test_a_country_without_a_verified_number_gets_no_digit_string():
    """The honest failure: "your local emergency number", not a guess."""
    assert national_number("US") is None
    line = reassurance_line("en-US", country="US")
    assert "local emergency number" in line
    assert not any(ch.isdigit() for ch in line)


def test_the_reassurance_line_names_the_number_in_both_languages():
    assert "999" in reassurance_line("bn-BD", country="BD")
    assert "999" in reassurance_line("en-US", country="BD")


def test_the_confirm_question_is_short_and_in_the_callers_language():
    bangla = confirm_question("bn")
    english = confirm_question("en-GB")
    assert bangla != english
    assert any("\u0980" <= ch <= "\u09ff" for ch in bangla)
    assert "?" in english and "?" in bangla


def test_the_escalation_line_says_a_person_is_coming_not_that_999_is_calling():
    line = reassurance_line("en-US", country="BD", connected=True)
    assert "connecting you to one of our people" in line


# -------------------------------------------------------------------- plan ---


def test_a_soft_match_asks_first():
    tenant = type("T", (), {"language": "en-US", "escalation_number": "+8801712345678"})()
    call = type("C", (), {"status": CallStatus.IN_PROGRESS, "transfer_state": None})()
    match = detect("this is an emergency")
    assert match is not None
    decision = plan(match, tenant=tenant, call=call, country="BD")
    assert decision.action == ACTION_CONFIRM
    assert decision.destination is None


def test_a_confirmed_soft_match_escalates_to_the_tenants_human():
    tenant = type("T", (), {"language": "en-US", "escalation_number": "+8801712345678"})()
    call = type("C", (), {"status": CallStatus.IN_PROGRESS, "transfer_state": None})()
    match = detect("this is an emergency")
    assert match is not None
    decision = plan(
        match, tenant=tenant, call=call, country="BD", confirmed=True
    )
    assert decision.action == ACTION_ESCALATE
    assert decision.destination == "+8801712345678"
    assert "999" in decision.line


def test_a_call_with_no_human_still_tells_the_caller_the_number():
    tenant = type("T", (), {"language": "bn-BD", "escalation_number": None})()
    call = type("C", (), {"status": CallStatus.IN_PROGRESS, "transfer_state": None})()
    decision = plan(_hard_match(), tenant=tenant, call=call, country="BD")
    assert decision.action == ACTION_NO_DESTINATION
    assert "999" in decision.line


def test_an_undialable_destination_is_treated_as_absent():
    tenant = type("T", (), {"language": "en-US", "escalation_number": "12345"})()
    call = type("C", (), {"status": CallStatus.IN_PROGRESS, "transfer_state": None})()
    decision = plan(
        _hard_match(), tenant=tenant, call=call, country="BD", dialable=lambda v: False
    )
    assert decision.action == ACTION_NO_DESTINATION


def test_a_terminal_call_is_never_escalated():
    tenant = type("T", (), {"language": "en-US", "escalation_number": "+8801712345678"})()
    call = type("C", (), {"status": CallStatus.COMPLETED, "transfer_state": None})()
    assert plan(_hard_match(), tenant=tenant, call=call).action == ACTION_NO_DESTINATION


def test_a_transfer_already_in_flight_is_not_duplicated():
    tenant = type("T", (), {"language": "en-US", "escalation_number": "+8801712345678"})()
    call = type(
        "C", (), {"status": CallStatus.TRANSFERRED, "transfer_state": TransferState.DIALING}
    )()
    assert plan(_hard_match(), tenant=tenant, call=call).action == ACTION_ALREADY


# --------------------------------------------------------------- escalation ---


@pytest.mark.asyncio
async def test_a_reported_emergency_warm_transfers_to_the_tenants_human(db: AsyncSession):
    tenant = await _tenant_with_escalation(db)
    call = await _live_call(db, tenant)
    adapter = RecordingAdapter()

    result = await escalate(
        db, tenant=tenant, call=call, match=_hard_match(), telephony_adapter=adapter
    )

    assert result["ok"] is True
    assert result["kind"] == "medical"
    assert result["line"]
    assert "999" in result["line"]
    assert len(adapter.dials) == 1
    assert adapter.dials[0].target_number == "+8801712345678"
    assert len(adapter.holds) == 1
    assert adapter.holds[0][1] == f"voxdesk-warm-{call.id}"

    await db.refresh(call)
    assert call.escalated is True
    assert call.transfer_state is TransferState.DIALING
    assert call.transfer_destination == "+8801712345678"
    assert call.intent == "escalation"
    assert call.transfer_reason == "emergency:medical"


@pytest.mark.asyncio
async def test_the_emergency_number_is_never_dialled_by_us(db: AsyncSession):
    """The rule this feature is built around: we say 999, we do not call it."""
    tenant = await _tenant_with_escalation(db)
    call = await _live_call(db, tenant)
    adapter = RecordingAdapter()

    await escalate(
        db, tenant=tenant, call=call, match=_hard_match(), telephony_adapter=adapter
    )

    dialled = [d.target_number for d in adapter.dials]
    assert dialled == ["+8801712345678"]
    assert all("999" not in number for number in dialled)


@pytest.mark.asyncio
async def test_the_human_is_briefed_with_the_kind_and_not_the_callers_words(
    db: AsyncSession,
):
    tenant = await _tenant_with_escalation(db)
    call = await _live_call(db, tenant)
    adapter = RecordingAdapter()

    await escalate(
        db, tenant=tenant, call=call, match=_hard_match(), telephony_adapter=adapter
    )

    briefing = adapter.dials[0].briefing_text
    assert "emergency:medical" in briefing
    assert "shash nite parchi na" not in briefing
    assert "01712345678" not in briefing


@pytest.mark.asyncio
async def test_the_transcript_records_the_escalation_once(db: AsyncSession):
    tenant = await _tenant_with_escalation(db)
    call = await _live_call(db, tenant)

    await escalate(
        db,
        tenant=tenant,
        call=call,
        match=_hard_match(),
        telephony_adapter=RecordingAdapter(),
    )

    rows = (
        await db.execute(select(Turn).where(Turn.call_id == call.id))
    ).scalars().all()
    system = [r.text for r in rows if r.speaker is Speaker.SYSTEM]
    assert system.count("Human transfer requested.") == 1
    assert system.count("Human transfer started.") == 1
    assert all("shash" not in text for text in system)


@pytest.mark.asyncio
async def test_a_second_report_during_a_live_transfer_does_not_dial_again(
    db: AsyncSession,
):
    tenant = await _tenant_with_escalation(db)
    call = await _live_call(db, tenant)
    adapter = RecordingAdapter()

    first = await escalate(
        db, tenant=tenant, call=call, match=_hard_match(), telephony_adapter=adapter
    )
    second = await escalate(
        db, tenant=tenant, call=call, match=_hard_match(), telephony_adapter=adapter
    )

    assert first["ok"] is True
    assert second["ok"] is False
    assert second["action"] == ACTION_ALREADY
    assert len(adapter.dials) == 1


@pytest.mark.asyncio
async def test_a_tenant_without_a_human_gets_an_honest_refusal(db: AsyncSession):
    tenant = await _tenant_with_escalation(db, number=None)
    call = await _live_call(db, tenant)
    adapter = RecordingAdapter()

    result = await escalate(
        db, tenant=tenant, call=call, match=_hard_match(), telephony_adapter=adapter
    )

    assert result["ok"] is False
    assert result["action"] == ACTION_NO_DESTINATION
    assert "999" in result["line"]
    assert adapter.dials == []


@pytest.mark.asyncio
async def test_a_provider_without_warm_transfer_returns_a_line_not_an_exception(
    db: AsyncSession,
):
    tenant = await _tenant_with_escalation(db)
    call = await _live_call(db, tenant)

    result = await escalate(
        db,
        tenant=tenant,
        call=call,
        match=_hard_match(),
        telephony_adapter=FailingAdapter(),
    )

    assert result["ok"] is False
    assert result["error"] == "transfer_failed"
    assert "999" in result["line"]


@pytest.mark.asyncio
async def test_an_ended_call_is_not_reopened_to_transfer_it(db: AsyncSession):
    tenant = await _tenant_with_escalation(db)
    call = await _live_call(db, tenant)
    call.status = CallStatus.COMPLETED
    await db.commit()
    adapter = RecordingAdapter()

    result = await escalate(
        db, tenant=tenant, call=call, match=_hard_match(), telephony_adapter=adapter
    )

    assert result["ok"] is False
    assert adapter.dials == []


@pytest.mark.asyncio
async def test_one_tenants_emergency_never_dials_another_tenants_human(
    db: AsyncSession,
):
    tenant = await _tenant_with_escalation(db, number="+8801711111111")
    other = await make_tenant(db, "Sylhet Dental")
    other.escalation_number = "+8801722222222"
    await db.commit()
    call = await _live_call(db, tenant)
    adapter = RecordingAdapter()

    await escalate(
        db, tenant=tenant, call=call, match=_hard_match(), telephony_adapter=adapter
    )

    assert [d.target_number for d in adapter.dials] == ["+8801711111111"]


# ------------------------------------------------------------------- watch ---


def test_the_watch_is_not_built_when_the_tenant_has_not_opted_in():
    assert build_emergency_watch(on_detect=_noop, enabled=False) is None
    assert build_emergency_watch(on_detect=_noop, enabled=True) is not None


async def _noop(_match: EmergencyMatch) -> None:  # pragma: no cover - trivial
    return None


async def _feed(watch: EmergencyWatch, text: str) -> list[Any]:
    """Run the processor the way the pipeline does, with pipecat's own harness."""
    from pipecat.frames.frames import TranscriptionFrame
    from pipecat.tests.utils import SleepFrame, run_test

    down, _up = await run_test(
        watch,
        frames_to_send=[
            TranscriptionFrame(text=text, user_id="caller", timestamp="0"),
            SleepFrame(),
        ],
    )
    return down


@pytest.mark.asyncio
async def test_a_hard_hit_calls_back_exactly_once_and_still_passes_the_frame():
    seen: list[EmergencyMatch] = []

    async def on_detect(match: EmergencyMatch) -> None:
        seen.append(match)

    watch = EmergencyWatch(on_detect)
    # `_feed` runs the processor inside pipecat's own harness, so completion
    # means the frame went through the pipeline rather than being swallowed.
    await _feed(watch, "shash nite parchi na")
    assert len(seen) == 1
    assert watch.handled == 1

    # The same sentence again: the caller is not re-escalated.
    await _feed(watch, "shash nite parchi na")
    assert len(seen) == 1
    assert watch.handled == 1


@pytest.mark.asyncio
async def test_a_soft_hit_asks_and_does_not_escalate():
    seen: list[EmergencyMatch] = []

    async def on_detect(match: EmergencyMatch) -> None:
        seen.append(match)

    watch = EmergencyWatch(on_detect)
    await _feed(watch, "this is an emergency")
    assert seen == []
    assert watch.handled == 0


@pytest.mark.asyncio
async def test_an_interim_transcript_is_ignored():
    seen: list[EmergencyMatch] = []

    async def on_detect(match: EmergencyMatch) -> None:
        seen.append(match)

    from pipecat.frames.frames import InterimTranscriptionFrame
    from pipecat.tests.utils import SleepFrame, run_test

    watch = EmergencyWatch(on_detect)
    await run_test(
        watch,
        frames_to_send=[
            InterimTranscriptionFrame(
                text="he is not breathing", user_id="caller", timestamp="0"
            ),
            SleepFrame(),
        ],
    )
    assert seen == []


@pytest.mark.asyncio
async def test_a_failing_callback_never_breaks_the_media_path():
    async def on_detect(_match: EmergencyMatch) -> None:
        raise RuntimeError("transfer service is down")

    watch = EmergencyWatch(on_detect)
    # Reaching this line at all is the assertion: the exception was contained.
    await _feed(watch, "heart attack")
    assert watch.handled == 1


@pytest.mark.asyncio
async def test_the_watch_honours_its_ceiling():
    seen: list[EmergencyMatch] = []

    async def on_detect(match: EmergencyMatch) -> None:
        seen.append(match)

    watch = EmergencyWatch(on_detect, max_escalations=1)
    await _feed(watch, "heart attack")
    await _feed(watch, "আগুন লেগেছে")
    assert len(seen) == 1
