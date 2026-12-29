"""P4 — claims, evidence and the Truth Guard, in the order they run.

Three layers, tested where each one actually lives:

* :mod:`app.trust.claims` — what a sentence claims. Pure functions; the tests are
  the specification of what counts as a money/percent/date/quantity/availability/
  completion claim, in Bangla and English digits both.
* :mod:`app.trust.evidence` — what the call has established, with provenance. A
  failed tool result proves nothing, an approved KB chunk proves what it says.
* :mod:`app.trust.guard` — the decision, as a pipecat frame processor on the
  voice path and as a string transform on SMS/chat, plus the ``claim_checks``
  rows an operator reads afterwards.

The last section drives the real ``TextAgent`` reply path with a scripted
provider, so "the guard runs on chat/SMS too" is a fact and not a claim.
"""
from __future__ import annotations

from sqlalchemy import select

from app.agent.functions import FunctionHandlers
from app.db.trust_models import ClaimCheck
from app.trust.claims import (
    ClaimKind,
    claim_kinds,
    extract_claims,
    normalise_amount,
    split_sentences,
)
from app.trust.evidence import CallEvidence, EvidenceItem, EvidenceLedger, record_kb_hits
from app.trust.guard import (
    REASON_CREDENTIAL,
    REASON_UNSUPPORTED,
    TruthGuard,
    TruthGuardProcessor,
    guard_text_reply,
    persist_verdict,
)
from app.trust.truth_gate import SAFE_FALLBACK_BN, SAFE_FALLBACK_EN

# --------------------------------------------------------------------------- #
# claims: what was said
# --------------------------------------------------------------------------- #


def test_a_price_in_either_script_is_the_same_claim():
    english = extract_claims("The visit costs ৳1,500.")
    bangla = extract_claims("ভিজিটের খরচ ১৫০০ টাকা।")

    assert [(claim.kind, claim.value) for claim in english] == [(ClaimKind.MONEY, "1500.00")]
    assert [(claim.kind, claim.value) for claim in bangla] == [(ClaimKind.MONEY, "1500.00")]


def test_one_price_is_not_reported_three_times():
    claims = extract_claims("The total cost is ৳500 for 2 tickets.")
    money = [claim for claim in claims if claim.kind is ClaimKind.MONEY]
    assert len(money) == 1
    assert any(claim.kind is ClaimKind.QUANTITY and claim.value == "2" for claim in claims)


def test_percentages_and_quantities_are_claims_of_their_own():
    claims = extract_claims("Get 10% off and delivery in 3 days.")
    kinds = {claim.kind for claim in claims}
    assert ClaimKind.PERCENT in kinds
    assert ClaimKind.QUANTITY in kinds


def test_dates_and_clock_times_are_scheduling_claims():
    claims = extract_claims("Your appointment is 2026-12-27 at 10:30 am.")
    values = {claim.value for claim in claims if claim.kind is ClaimKind.DATE_TIME}
    assert "2026-12-27" in values
    assert "10:30" in values


def test_a_bare_today_is_chit_chat_not_a_scheduling_claim():
    assert extract_claims("How are you today?") == []
    assert any(
        claim.kind is ClaimKind.DATE_TIME
        for claim in extract_claims("Your appointment is tomorrow.")
    )


def test_availability_and_completion_are_claimed_in_both_languages():
    assert [claim.value for claim in extract_claims("That slot is available.")] == ["yes"]
    assert [claim.value for claim in extract_claims("ওই স্লট খালি নেই।")] == ["no"]
    assert [claim.value for claim in extract_claims("It is booked.")] == ["booked"]
    assert [claim.value for claim in extract_claims("রিফান্ড হয়ে গেছে।")] == ["refunded"]


def test_normalisation_and_splitting():
    assert normalise_amount("৳1,234.5") == "1234.50"
    assert split_sentences("Hello there. It is 10:30 now। See you!") == [
        "Hello there.",
        "It is 10:30 now।",
        "See you!",
    ]
    assert claim_kinds("") == ()


# --------------------------------------------------------------------------- #
# evidence: what can be backed up
# --------------------------------------------------------------------------- #


def test_a_tool_result_becomes_evidence_with_its_source():
    ledger = EvidenceLedger()
    added = ledger.record_tool_result(
        "check_availability",
        {"ok": True, "fee_bdt": 1500, "slots": [{"when": "2026-12-27T10:30"}]},
    )

    assert added >= 2
    values = {item.value for item in ledger.items()}
    assert "1500.00" in values
    sources = " ".join(item.source for item in ledger.items())
    assert "tool:check_availability" in sources


def test_a_list_of_slot_strings_is_evidence_for_each_slot():
    """The shape every calendar tool returns must actually prove something.

    ``{"slots": ["15:00"]}`` used to record nothing at all: the walker descended
    into the list and then treated each *string* as a payload of its own, which a
    dict/list walker cannot read. The agent could therefore never say the slot
    the calendar had just confirmed — on a text channel it got the
    confirm-and-call-back fallback instead of the answer.
    """
    ledger = EvidenceLedger()
    added = ledger.record_tool_result("check_availability", {"slots": ["15:00", "16:30"]})

    assert added == 2
    assert ledger.snapshot().allowed_values(ClaimKind.DATE_TIME) == frozenset(
        {"15:00", "16:30"}
    )


def test_a_boolean_availability_answer_is_evidence():
    """``available: true`` is the canonical answer, and a bool is also an int.

    The numeric branch used to swallow the boolean and record nothing, so "yes,
    that slot is free" was withheld no matter what the tool said.
    """
    ledger = EvidenceLedger()
    assert ledger.record_tool_result("check_availability", {"available": True}) == 1
    assert ledger.snapshot().allowed_values(ClaimKind.AVAILABILITY) == frozenset({"yes"})

    busy = EvidenceLedger()
    busy.record_tool_result("check_availability", {"available": False})
    assert busy.snapshot().allowed_values(ClaimKind.AVAILABILITY) == frozenset({"no"})


def test_a_failed_tool_result_proves_nothing():
    ledger = EvidenceLedger()
    assert ledger.record_tool_result("book_appointment", {"ok": False, "status": "booked"}) == 0
    assert ledger.items() == ()


def test_a_pending_status_does_not_prove_completion():
    ledger = EvidenceLedger()
    ledger.record_tool_result("book_appointment", {"ok": True, "status": "pending"})
    assert ledger.snapshot().allowed_values(ClaimKind.COMPLETION) == frozenset()


def test_a_kb_chunk_proves_what_it_states_and_names_itself():
    ledger = EvidenceLedger()
    ledger.add_kb_chunk(document_id="doc-7", chunk_id=3, text="Our standard fee is ৳2,000.")

    evidence = ledger.snapshot()
    assert "2000.00" in evidence.allowed_values(ClaimKind.MONEY)
    assert any(source.startswith("kb:doc-7#chunk-3") for source in evidence.sources)


def test_business_rules_are_evidence_too():
    ledger = EvidenceLedger()
    ledger.add_business_rule(rule_id="pricing#2", text="Delivery takes 3 days.")
    assert "3" in ledger.snapshot().allowed_values(ClaimKind.QUANTITY)


def test_kb_hits_are_read_from_whichever_shape_retrieval_returns():
    ledger = EvidenceLedger()

    class Row:
        document_id = "doc-1"
        chunk_index = 2
        text = "The fee is ৳300."
        score = 0.81

    assert record_kb_hits(ledger, [Row(), {"document_id": None, "text": "ignored"}]) >= 1
    assert ("tool" not in " ".join(ledger.snapshot().sources))


def test_the_gate_view_agrees_with_the_guard_view():
    ledger = EvidenceLedger()
    ledger.record_tool_result(
        "book_appointment", {"ok": True, "status": "confirmed", "amount_bdt": 4500}
    )
    facts = ledger.snapshot().facts()

    assert "4500.00" in facts.allowed_prices
    assert facts.booking_confirmed is True
    assert facts.sources


# --------------------------------------------------------------------------- #
# the guard's decision
# --------------------------------------------------------------------------- #


def _guard_with_fee():
    ledger = EvidenceLedger()
    ledger.record_tool_result(
        "check_availability", {"ok": True, "fee_bdt": 1500, "slots": [{"when": "2026-12-27"}]}
    )
    return TruthGuard(), ledger.snapshot()


async def test_a_sourced_price_is_spoken_unchanged():
    guard, evidence = _guard_with_fee()
    outcome = guard.check("The visit costs ৳1,500.", evidence)
    assert outcome.clean
    assert outcome.spoken == "The visit costs ৳1,500."


async def test_an_unsourced_price_is_replaced_not_repaired():
    guard, evidence = _guard_with_fee()
    outcome = guard.check("The visit costs ৳9,999.", evidence)

    assert not outcome.clean
    assert outcome.spoken == SAFE_FALLBACK_EN
    assert "9,999" not in outcome.spoken
    assert REASON_UNSUPPORTED in outcome.withheld[0].reasons


async def test_a_bangla_caller_hears_a_bangla_fallback():
    guard, evidence = _guard_with_fee()
    outcome = guard.check("ভিজিটের খরচ ৯৯৯৯ টাকা।", evidence)
    assert outcome.spoken == SAFE_FALLBACK_BN


async def test_asking_for_a_pin_is_never_spoken_even_with_evidence():
    guard, evidence = _guard_with_fee()
    outcome = guard.check("Please read me the OTP you received.", evidence)

    assert not outcome.clean
    assert REASON_CREDENTIAL in outcome.withheld[0].reasons
    assert "OTP" not in outcome.spoken


async def test_reassurance_about_pins_passes_through():
    guard, evidence = _guard_with_fee()
    outcome = guard.check("We never ask for your PIN or OTP.", evidence)
    assert outcome.clean


async def test_a_failed_booking_does_not_let_the_agent_say_booked():
    ledger = EvidenceLedger()
    ledger.record_tool_result("book_appointment", {"ok": False, "status": "failed"})
    guard = TruthGuard()

    outcome = guard.check("You're all booked for Sunday.", ledger.snapshot())

    assert not outcome.clean
    assert outcome.spoken == SAFE_FALLBACK_EN


async def test_a_confirmed_booking_may_be_announced():
    ledger = EvidenceLedger()
    ledger.record_tool_result("book_appointment", {"ok": True, "status": "confirmed"})
    outcome = TruthGuard().check("You're booked and confirmed.", ledger.snapshot())
    assert outcome.clean


async def test_a_partly_supported_reply_keeps_the_good_half():
    guard, evidence = _guard_with_fee()
    outcome = guard.check("Happy to help. The fee is ৳9,999.", evidence)

    assert outcome.spoken.startswith("Happy to help.")
    assert SAFE_FALLBACK_EN in outcome.spoken
    assert "9,999" not in outcome.spoken


async def test_a_guard_exception_withholds_rather_than_waves_through(monkeypatch):
    guard, evidence = _guard_with_fee()

    def explode(*_args, **_kwargs):
        raise RuntimeError("regex engine fell over")

    monkeypatch.setattr("app.trust.guard.extract_claims", explode)
    outcome = guard.check("The fee is ৳9,999.", evidence)

    assert not outcome.clean
    assert outcome.spoken == SAFE_FALLBACK_EN


async def test_guard_text_reply_uses_a_ledger_directly():
    ledger = EvidenceLedger()
    ledger.record_tool_result("answer_question", {"ok": True, "text": "Fee is ৳700."})
    outcome = guard_text_reply("The fee is ৳700.", ledger=ledger)
    assert outcome.clean


# --------------------------------------------------------------------------- #
# what counts as an availability claim, and what the business already knows
# --------------------------------------------------------------------------- #


async def test_a_slot_availability_claim_needs_evidence():
    outcome = TruthGuard().check("The 10am slot is available.", CallEvidence())
    assert not outcome.clean
    assert outcome.withheld[0].claims[0].kind is ClaimKind.AVAILABILITY


async def test_sold_out_is_a_claim_even_with_no_subject():
    outcome = TruthGuard().check("We are sold out.", CallEvidence())
    assert not outcome.clean


async def test_opening_hours_small_talk_is_not_withheld():
    """The guard exists to stop invented facts, not to make the agent tongue-tied."""
    outcome = TruthGuard().check("We are open today, how can I help?", CallEvidence())
    assert outcome.clean
    assert outcome.spoken == "We are open today, how can I help?"


async def test_the_tenants_knowledge_base_is_evidence_with_its_key(db, tenant_a):
    """What the business wrote down is sourced to the business, by key."""
    from tests.acd_support import live_call, production

    tenant_a.knowledge_base = {
        "hours": "We are open Saturday to Thursday, 9am to 6pm.",
        "services": ["Dental checkup costs ৳1,500."],
    }
    environment = await production(db, tenant_a)
    call = await live_call(db, tenant_a, environment)
    handlers = FunctionHandlers(db, tenant_a, call)

    sources = " ".join(handlers.evidence.snapshot().sources)
    assert "rule:knowledge_base/hours#0" in sources
    assert "rule:knowledge_base/services#0" in sources

    guard = TruthGuard()
    assert guard.check("A dental checkup costs ৳1,500.", handlers.evidence.snapshot()).clean
    assert not guard.check("A dental checkup costs ৳9,000.", handlers.evidence.snapshot()).clean


# --------------------------------------------------------------------------- #
# the voice path: a FrameProcessor between the LLM and TTS
# --------------------------------------------------------------------------- #


class _Sink(TruthGuardProcessor):
    """The processor with its output captured instead of pushed."""

    def __init__(self, **kwargs) -> None:
        super().__init__(**kwargs)
        self.pushed: list = []

    async def push_frame(self, frame, direction=None):
        self.pushed.append(frame)


async def test_the_processor_rewrites_the_frame_before_tts():
    from pipecat.frames.frames import TextFrame

    ledger = EvidenceLedger()
    ledger.record_tool_result("check_availability", {"ok": True, "fee_bdt": 1500})
    processor = _Sink(ledger=ledger)
    frame = TextFrame(text="The fee is ৳9,999.")

    await processor.process_frame(frame, None)

    assert processor.pushed[-1].text == SAFE_FALLBACK_EN
    assert processor.stats["withheld"] == 1


async def test_the_processor_leaves_a_sourced_frame_alone():
    from pipecat.frames.frames import TextFrame

    ledger = EvidenceLedger()
    ledger.record_tool_result("check_availability", {"ok": True, "fee_bdt": 1500})
    processor = _Sink(ledger=ledger)
    frame = TextFrame(text="The fee is ৳1,500.")

    await processor.process_frame(frame, None)

    assert processor.pushed[-1].text == "The fee is ৳1,500."
    assert processor.stats["withheld"] == 0


async def test_non_text_frames_pass_untouched():
    from pipecat.frames.frames import EndFrame

    processor = _Sink(ledger=EvidenceLedger())
    frame = EndFrame()
    await processor.process_frame(frame, None)
    assert processor.pushed == [frame]


async def test_evidence_can_arrive_after_the_processor_is_built():
    from pipecat.frames.frames import TextFrame

    processor = _Sink(ledger=EvidenceLedger())
    processor.add_evidence(
        [EvidenceItem(ClaimKind.MONEY, "250.00", "rule:refunds#1", "refund fee is ৳250")]
    )
    frame = TextFrame(text="The refund fee is ৳250.")
    await processor.process_frame(frame, None)
    assert frame.text == "The refund fee is ৳250."


# --------------------------------------------------------------------------- #
# the audit trail
# --------------------------------------------------------------------------- #


async def test_a_withheld_sentence_is_written_to_claim_checks(db, tenant_a):
    from tests.acd_support import live_call, production

    environment = await production(db, tenant_a)
    call = await live_call(db, tenant_a, environment)
    ledger = EvidenceLedger(call_id=call.id)
    recorded = []

    async def on_withheld(verdict):
        recorded.append(verdict)
        await persist_verdict(db, tenant_id=tenant_a.id, verdict=verdict, call_id=call.id)

    guard = TruthGuard(on_withheld=on_withheld)
    await guard.check_and_report("The fee is ৳9,999.", ledger.snapshot())

    rows = (await db.scalars(select(ClaimCheck).where(ClaimCheck.tenant_id == tenant_a.id))).all()
    assert len(recorded) == len(rows) == 1
    assert rows[0].blocked is True
    assert rows[0].verdict == "unsupported"
    assert REASON_UNSUPPORTED in rows[0].reasons
    assert "9,999" in rows[0].sentence


async def test_a_posthoc_finding_is_not_labelled_a_block(db, tenant_a):
    from tests.acd_support import live_call, production

    environment = await production(db, tenant_a)
    call = await live_call(db, tenant_a, environment)
    guard = TruthGuard()
    outcome = guard.check("The fee is ৳9,999.", CallEvidence())
    await persist_verdict(
        db, tenant_id=tenant_a.id, verdict=outcome.withheld[0], call_id=call.id, mode="posthoc"
    )

    row = (await db.scalars(select(ClaimCheck).where(ClaimCheck.tenant_id == tenant_a.id))).one()
    assert row.mode == "posthoc"
    assert row.blocked is False


# --------------------------------------------------------------------------- #
# the tools feed the guard
# --------------------------------------------------------------------------- #


async def test_the_dispatcher_records_what_a_tool_proved(db, tenant_a):
    from tests.acd_support import live_call, production

    environment = await production(db, tenant_a)
    call = await live_call(db, tenant_a, environment)
    handlers = FunctionHandlers(db, tenant_a, call)

    await handlers.dispatch("check_availability", {"when": "2026-12-30T11:00"})

    # Whatever the calendar fakes returned, the ledger now has a tool source and
    # the guard can read it without the pipeline threading anything through.
    assert isinstance(handlers.evidence, EvidenceLedger)
    assert all(item.source.startswith("tool:") for item in handlers.evidence.items())


async def test_the_text_agent_withholds_an_unsourced_price(db, tenant_a, monkeypatch):
    """The chat/SMS path runs the same guard on the same evidence, end to end."""
    from app.agent import text_agent as text_agent_module
    from tests.acd_support import live_call, production

    environment = await production(db, tenant_a)
    call = await live_call(db, tenant_a, environment)
    handlers = FunctionHandlers(db, tenant_a, call)

    # The provider loop is the only thing faked: it answers with a price no tool
    # ever returned, which is exactly the failure this layer exists to catch.
    monkeypatch.setattr(text_agent_module, "_openai_style_client", lambda provider, key: object())

    async def fake_complete(client, model, messages, tools, temperature, *, provider):
        return "The visit fee is ৳9,999, see you Sunday.", [], None, None

    monkeypatch.setattr(text_agent_module, "_complete_openai", fake_complete)
    monkeypatch.setattr(
        text_agent_module,
        "resolve",
        lambda tenant: type("S", (), {"provider": "openai", "model": "gpt-4o-mini"})(),
    )
    monkeypatch.setattr(
        text_agent_module,
        "validate_llm_config",
        lambda selection: type("V", (), {"provider": "openai", "model": "gpt-4o-mini"})(),
    )
    monkeypatch.setattr(text_agent_module, "api_key_for", lambda provider: "test-key")

    agent = text_agent_module.TextAgent(tenant_a, handlers, channel="sms")
    result = await agent.complete_turn([], "how much is the visit?")

    assert "9,999" not in result["reply"]
    assert SAFE_FALLBACK_EN in result["reply"]

    rows = (await db.scalars(select(ClaimCheck).where(ClaimCheck.tenant_id == tenant_a.id))).all()
    assert len(rows) == 1
    assert rows[0].mode == "realtime"
    assert "9,999" in rows[0].sentence
