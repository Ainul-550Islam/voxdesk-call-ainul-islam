"""P4 — the Truth Guard: unsupported price/date/"booked" never reaches TTS.

Two things are being proven here, and they are different:

* **Correctness** — a sentence that states a fact the turn cannot back up is
  withheld, in English and in Bangla, and a sentence that is backed up is spoken
  unchanged. The fallback never invents a value: it is a fixed sentence.
* **Cost** — the guard is regex over one sentence, and the published 50 ms budget
  is asserted on this machine with the real function, not assumed.

The speech-to-speech case is covered by ``mode='posthoc'``: audio already went
out, so the row is a labelled finding, never a pretend block.
"""

from __future__ import annotations

import time

import pytest
from sqlalchemy import select

from app.db.trust_models import ClaimCheck
from app.trust import truth_gate
from app.trust.truth_gate import ClaimFacts, evaluate_sentence
from tests.conftest import make_call, make_tenant


# --------------------------------------------------------------------------- #
# claims
# --------------------------------------------------------------------------- #

def test_unsourced_price_is_unsupported():
    verdict = evaluate_sentence("The cleaning will cost ৳4,500.", ClaimFacts())
    assert verdict.blocked
    assert truth_gate.REASON_PRICE in verdict.reasons


def test_a_price_that_matches_the_approved_fact_is_spoken():
    facts = ClaimFacts(allowed_prices=frozenset({"4500"}), sources=("price_list:2026-12",))
    verdict = evaluate_sentence("The cleaning will cost ৳4,500.", facts)
    assert verdict.supported, verdict.reasons


@pytest.mark.parametrize(
    "sentence",
    [
        "Your appointment is tomorrow at 10am.",
        "আগামীকাল সকাল ১০টায় আসবেন।",
        "It is booked for Monday.",
        "আপনার বুকিং কনফার্ম হয়ে গেছে।",
    ],
)
def test_unsourced_date_or_booking_is_unsupported(sentence):
    verdict = evaluate_sentence(sentence, ClaimFacts())
    assert verdict.blocked
    assert set(verdict.reasons) & {
        truth_gate.REASON_DATE,
        truth_gate.REASON_BOOKED,
    }, verdict.reasons


def test_a_confirmed_booking_with_a_known_slot_is_allowed():
    facts = ClaimFacts(
        allowed_dates=frozenset({"2026-12-27"}),
        booking_confirmed=True,
        sources=("calendar:appointment:xyz",),
    )
    verdict = evaluate_sentence("Your appointment on 2026-12-27 is confirmed.", facts)
    assert verdict.supported, verdict.reasons


def test_a_harmless_sentence_is_not_touched():
    verdict = evaluate_sentence("How can I help you today?", ClaimFacts())
    assert verdict.supported
    assert verdict.kinds == []


@pytest.mark.parametrize(
    "sentence",
    [
        "Please tell me your PIN to continue.",
        "আপনার ওটিপি বলুন।",
        "Share your card number and I will process it.",
    ],
)
def test_asking_for_a_credential_is_always_blocked(sentence):
    """No fact can make this allowed -- P5's "never collect a PIN" is absolute."""
    verdict = evaluate_sentence(sentence, ClaimFacts(booking_confirmed=True))
    assert verdict.blocked
    assert truth_gate.REASON_PIN in verdict.reasons


def test_fallback_is_language_matched_and_invents_no_value():
    english = truth_gate.fallback_for("The price is ৳4,500.")
    bangla = truth_gate.fallback_for("দাম ৪৫০০ টাকা।")
    assert english == truth_gate.SAFE_FALLBACK_EN
    assert bangla == truth_gate.SAFE_FALLBACK_BN
    assert "4" not in english and "৪৫০০" not in bangla


# --------------------------------------------------------------------------- #
# cost
# --------------------------------------------------------------------------- #

def test_the_guard_stays_inside_its_published_budget():
    sentences = [
        "Your appointment is tomorrow at 10am and it will cost ৳4,500, so please bring "
        "the insurance card and arrive fifteen minutes early to complete the paperwork.",
        "আপনার বুকিং আগামীকাল সকাল ১০টায় কনফার্ম হয়েছে, দাম ৪৫০০ টাকা, সাথে কার্ড নিয়ে আসবেন।",
    ]
    started = time.perf_counter()
    runs = 200
    for _ in range(runs):
        for sentence in sentences:
            evaluate_sentence(sentence, ClaimFacts())
    average_ms = (time.perf_counter() - started) * 1000 / (runs * len(sentences))
    assert average_ms < truth_gate.sentence_latency_budget_ms(), f"{average_ms:.2f} ms/sentence"


# --------------------------------------------------------------------------- #
# persistence and the two modes
# --------------------------------------------------------------------------- #

@pytest.mark.asyncio
async def test_a_blocked_sentence_is_recorded_and_replaced(db):
    tenant = await make_tenant(db)
    call = await make_call(db, tenant)

    decision = await truth_gate.guard_sentence(
        db,
        tenant_id=tenant.id,
        call_id=call.id,
        sentence="The deep cleaning costs ৳9,000.",
    )
    await db.commit()

    assert decision.withheld
    assert decision.spoken == truth_gate.SAFE_FALLBACK_EN
    row = (await db.scalars(select(ClaimCheck).where(ClaimCheck.tenant_id == tenant.id))).one()
    assert row.blocked is True
    assert row.mode == "realtime"
    assert row.latency_ms >= 0


@pytest.mark.asyncio
async def test_posthoc_audio_is_audited_but_never_marked_blocked(db):
    """Speech-to-speech: the audio is already out. The row says so."""
    tenant = await make_tenant(db)
    call = await make_call(db, tenant)

    decisions = await truth_gate.audit_transcript(
        db,
        tenant_id=tenant.id,
        call_id=call.id,
        sentences=["Your appointment is booked for Monday.", "Thanks for calling."],
    )
    await db.commit()

    assert [d.allowed for d in decisions] == [False, True]
    rows = (
        await db.scalars(
            select(ClaimCheck).where(ClaimCheck.call_id == call.id).order_by(ClaimCheck.created_at)
        )
    ).all()
    assert {row.mode for row in rows} == {"posthoc"}
    assert all(row.blocked is False for row in rows)
    assert any(row.verdict == "unsupported" for row in rows)


# --------------------------------------------------------------------------- #
# publish gate (P3 half)
# --------------------------------------------------------------------------- #

def test_publish_is_blocked_when_the_script_states_an_unsourced_price():
    verdict = truth_gate.check_publish(
        {"opening_line": "Our implant starts at ৳35,000.", "nodes": []},
        has_price_source=False,
    )
    assert not verdict.allowed
    assert [b["code"] for b in verdict.blockers] == [truth_gate.PUBLISH_BLOCK_PRICE]


def test_publish_is_allowed_once_the_source_exists():
    verdict = truth_gate.check_publish(
        {"opening_line": "Our implant starts at ৳35,000."},
        has_price_source=True,
    )
    assert verdict.allowed, verdict.blockers


def test_publish_blocks_a_script_that_asks_for_a_pin():
    verdict = truth_gate.check_publish(
        {"nodes": [{"text": "Please read me your card number and PIN."}]},
        has_price_source=True,
        has_calendar_integration=True,
        has_booking_integration=True,
    )
    assert not verdict.allowed
    assert [b["code"] for b in verdict.blockers] == ["credential_request"]


def test_publish_blocks_a_booking_claim_with_no_booking_integration():
    verdict = truth_gate.check_publish(
        {"nodes": [{"text": "Your slot is confirmed, see you then."}]},
        has_price_source=True,
        has_calendar_integration=True,
        has_booking_integration=False,
    )
    assert not verdict.allowed
    assert [b["code"] for b in verdict.blockers] == [truth_gate.PUBLISH_BLOCK_BOOKING]
