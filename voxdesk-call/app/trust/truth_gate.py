# File: app/trust/truth_gate.py — Truth Guard (P4) and the publish gate (P3)
"""Withhold an unsupported claim before it reaches TTS.

What "supported" means here is deliberately narrow and checkable: a sentence that
states a **price**, a **date/time**, or that something is **booked/confirmed** is
only allowed when the fact it states is present in the facts the turn was given
(an approved price row, a calendar slot, a booking row). Everything else passes.

Two rules are absolute and cannot be satisfied by any fact:

* Never ask for a card PIN or an OTP, in any language. P5 pays by a link that the
  caller opens *themselves*; voice never collects a credential. This is enforced
  here, in the same path that guards prices, so it cannot be forgotten in a
  payment branch.
* Never invent a number to fill a gap. When a claim is unsupported the guard
  returns a fixed fallback sentence, not a corrected price.

Cost: the real-time path is regex over one sentence, measured per call and stored
on every row. ``tests/trust/test_truth_gate.py`` asserts the 50 ms/sentence budget
on this machine rather than trusting the comment.

Speech-to-speech: an S2S model emits audio, so no text passes through the bus.
``mode='posthoc'`` rows are the audit trail for those calls -- the transcript is
checked after the fact, the verdict is labelled as post-hoc, and a blocked
post-hoc sentence is reported to the operator instead of being pretended away.
"""

from __future__ import annotations

import re
import time
import uuid
from dataclasses import dataclass, field
from typing import Any, Iterable, Sequence

from sqlalchemy.ext.asyncio import AsyncSession

from app.db.trust_models import ClaimCheck

#: Reasons are machine-readable codes; the operator UI maps them to prose.
REASON_PRICE = "price_not_sourced"
REASON_DATE = "date_not_sourced"
REASON_BOOKED = "booking_not_confirmed"
REASON_PIN = "pin_or_otp_request"
REASON_EMPTY = "empty_sentence"

PRICE_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"(?:৳|tk\.?|bdt|taka|টাকা)\s*([\d,০-৯]+(?:\.\d{1,2})?)", re.IGNORECASE),
    re.compile(r"([\d,০-৯]+(?:\.\d{1,2})?)\s*(?:৳|tk\b|taka\b|টাকা|bdt\b)", re.IGNORECASE),
    re.compile(
        r"(?:price|cost|fee|charge|rate|মূল্য|দাম|ফি|খরচ)\s*(?:is|will be|হলো|হবে|হচ্চে|হচ্ছে)?\s*"
        r"(?:৳|tk\.?|taka|টাকা)?\s*([\d,০-৯]+(?:\.\d{1,2})?)",
        re.IGNORECASE,
    ),
    re.compile(r"\$\s*([\d,]+(?:\.\d{1,2})?)"),
)

#: An explicit date or clock time is a scheduling claim on its own.
DATE_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"\b(\d{4}-\d{2}-\d{2})\b"),
    re.compile(r"\b(\d{1,2})[/.-](\d{1,2})[/.-](\d{2,4})\b"),
    re.compile(r"\b(\d{1,2})(?::(\d{2}))?\s*(am|pm)\b", re.IGNORECASE),
    re.compile(r"(সকাল|দুপুর|বিকাল|বিকেল|সন্ধ্যা|রাত)\s*([০-৯\d]{1,2})\s*(?:টা|টায়)"),
)

#: A bare "today"/"আজ" is only a claim when the sentence is actually about a
#: time-bound commitment: "How can I help you today?" schedules nothing. Without
#: this split the guard would withhold a greeting, and an over-eager guard gets
#: switched off -- which is worse than a narrow one.
DATE_PATTERNS_RELATIVE: tuple[re.Pattern[str], ...] = (
    re.compile(
        r"\b(today|tonight|tomorrow|monday|tuesday|wednesday|thursday|friday|saturday|sunday|"
        r"next week|this week)\b",
        re.IGNORECASE,
    ),
    re.compile(r"(আজকে|আগামীকাল|আজ|কাল|সোমবার|মঙ্গলবার|বুধবার|বৃহস্পতিবার|শুক্রবার|শনিবার|রবিবার)"),
)

SCHEDULING_CONTEXT = re.compile(
    r"\b(?:appointment|booking|booked|slot|visit|delivery|callback|call back|scheduled|"
    r"come in|arrive|pick ?up)\b"
    r"|(?:অ্যাপয়েন্টমেন্ট|বুকিং|স্লট|ভিজিট|ডেলিভারি|আসবেন|আসতে|এসে|কল\s*ব্যাক|সময়)",
    re.IGNORECASE,
)

BOOKED_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"\b(?:is|has been|was)\s+(?:booked|confirmed|reserved|scheduled)\b", re.IGNORECASE),
    re.compile(r"\b(?:i|we)(?:'ve| have)\s+(?:booked|confirmed|reserved)\b", re.IGNORECASE),
    re.compile(r"\byour\s+(?:appointment|booking|slot)\s+(?:is|has been)\b", re.IGNORECASE),
    re.compile(r"(বুকিং|অ্যাপয়েন্টমেন্ট|স্লট)\s*(?:হয়ে\s*গেছে|কনফার্ম|নিশ্চিত)"),
    re.compile(r"(কনফার্ম|নিশ্চিত)\s*(?:হয়ে\s*গেছে|করে\s*ফেলেছি|করা\s*হয়েছে)"),
)

#: Never allowed, whatever facts exist. The request verbs matter: "your PIN is
#: safe with bKash" is not a request, "please tell me your PIN" is.
PIN_REQUEST_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(
        r"(?:give|provide|tell|share|read|enter|confirm|send)\s+(?:me\s+)?(?:your\s+)?"
        r"(?:pin|otp|one[- ]time password|verification code|card number)",
        re.IGNORECASE,
    ),
    re.compile(
        r"(?:pin|otp|পিন|ওটিপি|ভেরিফিকেশন\s*কোড)[^.।]{0,40}?"
        r"(?:বলুন|বলবেন|দিন|দিবেন|পাঠান|জানান|শেয়ার\s*করুন)",
    ),
    re.compile(r"(?:আপনার|আপনি)\s*(?:পিন|ওটিপি|পিন\s*নম্বর)", re.IGNORECASE),
)

SAFE_FALLBACK_EN = "Let me confirm that and get back to you."
SAFE_FALLBACK_BN = "একটু যাচাই করে জানাচ্ছি।"

#: Facts are plain data so a caller (realtime pipeline, post-hoc audit, tests) can
#: build them from whatever source it trusts without importing a service.
@dataclass(slots=True)
class ClaimFacts:
    """What the sentence is allowed to say."""

    allowed_prices: frozenset[str] = frozenset()
    allowed_dates: frozenset[str] = frozenset()
    booking_confirmed: bool = False
    #: Provenance for the ledger/UI: which document or row said so.
    sources: tuple[str, ...] = ()

    def allows_price(self, value: str) -> bool:
        return _normalise_amount(value) in {_normalise_amount(v) for v in self.allowed_prices}

    def allows_date(self, value: str) -> bool:
        return _normalise_date(value) in {_normalise_date(v) for v in self.allowed_dates}


def _normalise_amount(value: str) -> str:
    cleaned = value.translate(str.maketrans("০১২৩৪৫৬৭৮৯", "0123456789"))
    cleaned = cleaned.replace(",", "").replace("৳", "").strip()
    try:
        return f"{float(cleaned):.2f}"
    except ValueError:
        return cleaned.lower()


def _normalise_date(value: str) -> str:
    cleaned = value.translate(str.maketrans("০১২৩৪৫৬৭৮৯", "0123456789")).strip().lower()
    return cleaned


@dataclass(slots=True)
class ClaimVerdict:
    """One sentence's verdict."""

    supported: bool
    reasons: list[str] = field(default_factory=list)
    kinds: list[str] = field(default_factory=list)
    latency_ms: float = 0.0
    sentence: str = ""

    @property
    def blocked(self) -> bool:
        return not self.supported


def _matches(sentence: str, patterns: Iterable[re.Pattern[str]]) -> list[re.Match[str]]:
    found: list[re.Match[str]] = []
    for pattern in patterns:
        found.extend(pattern.finditer(sentence))
    return found


def evaluate_sentence(sentence: str, facts: ClaimFacts | None = None) -> ClaimVerdict:
    """Pure verdict for one sentence. No I/O, no session, no clock surprise."""
    started = time.perf_counter()
    text = (sentence or "").strip()
    reasons: list[str] = []
    kinds: list[str] = []

    if not text:
        return ClaimVerdict(
            supported=False,
            reasons=[REASON_EMPTY],
            latency_ms=(time.perf_counter() - started) * 1000.0,
            sentence="",
        )

    granted = facts or ClaimFacts()

    if _matches(text, PIN_REQUEST_PATTERNS):
        reasons.append(REASON_PIN)
        kinds.append("credential")

    price_matches = _matches(text, PRICE_PATTERNS)
    if price_matches:
        kinds.append("price")
        unsourced = [
            match.group(1)
            for match in price_matches
            if match.lastindex and not granted.allows_price(match.group(1))
        ]
        if unsourced:
            reasons.append(REASON_PRICE)

    date_matches = _matches(text, DATE_PATTERNS)
    if SCHEDULING_CONTEXT.search(text):
        date_matches += _matches(text, DATE_PATTERNS_RELATIVE)
    if date_matches:
        kinds.append("date")
        unsourced = [
            match.group(0)
            for match in date_matches
            if not granted.allows_date(match.group(0))
        ]
        if unsourced:
            reasons.append(REASON_DATE)

    if _matches(text, BOOKED_PATTERNS):
        kinds.append("booking")
        if not granted.booking_confirmed:
            reasons.append(REASON_BOOKED)

    return ClaimVerdict(
        supported=not reasons,
        reasons=reasons,
        kinds=kinds,
        latency_ms=round((time.perf_counter() - started) * 1000.0, 3),
        sentence=text,
    )


#: Bengali *letters*. The Taka sign (৳, U+09F3) sits in the same Unicode block, so
#: a naive ``[\u0980-\u09FF]`` test marks "The price is ৳4,500" as Bangla and the
#: fallback would answer an English caller in Bengali.
BENGALI_LETTERS = re.compile(r"[\u0985-\u09B9\u09DC-\u09DF\u09F0-\u09F1]")


def is_bangla(text: str) -> bool:
    return bool(BENGALI_LETTERS.search(text or ""))


def fallback_for(sentence: str) -> str:
    """A safe sentence in the caller's language, never a corrected fact."""
    return SAFE_FALLBACK_BN if is_bangla(sentence) else SAFE_FALLBACK_EN


@dataclass(slots=True)
class GuardDecision:
    """What the pipeline does with the sentence."""

    allowed: bool
    spoken: str
    verdict: ClaimVerdict

    @property
    def withheld(self) -> bool:
        return not self.allowed


async def guard_sentence(
    session: AsyncSession | None,
    *,
    tenant_id: uuid.UUID,
    sentence: str,
    facts: ClaimFacts | None = None,
    call_id: uuid.UUID | None = None,
    mode: str = "realtime",
) -> GuardDecision:
    """Check one sentence, persist the verdict, and return what may be spoken.

    ``session=None`` is the read-only probe path (a dry-run in the builder UI):
    nothing is persisted and nothing is spoken.
    """
    if mode not in ("realtime", "posthoc"):
        raise ValueError("mode must be 'realtime' or 'posthoc'")
    verdict = evaluate_sentence(sentence, facts)
    decision = GuardDecision(
        allowed=verdict.supported,
        spoken=verdict.sentence if verdict.supported else fallback_for(verdict.sentence),
        verdict=verdict,
    )
    if session is not None:
        session.add(
            ClaimCheck(
                tenant_id=tenant_id,
                call_id=call_id,
                mode=mode,
                sentence=verdict.sentence,
                verdict="supported" if verdict.supported else "unsupported",
                reasons=list(verdict.reasons),
                latency_ms=verdict.latency_ms,
                # A post-hoc row was already spoken: it is a finding, not a block.
                blocked=(not verdict.supported) and mode == "realtime",
            )
        )
        await session.flush()
    return decision


async def audit_transcript(
    session: AsyncSession,
    *,
    tenant_id: uuid.UUID,
    call_id: uuid.UUID,
    sentences: Sequence[str],
    facts: ClaimFacts | None = None,
) -> list[GuardDecision]:
    """Post-hoc pass for speech-to-speech calls, labelled ``mode='posthoc'``."""
    decisions: list[GuardDecision] = []
    for sentence in sentences:
        decisions.append(
            await guard_sentence(
                session,
                tenant_id=tenant_id,
                sentence=sentence,
                facts=facts,
                call_id=call_id,
                mode="posthoc",
            )
        )
    return decisions


# --------------------------------------------------------------------------- #
# publish gate (P3)
# --------------------------------------------------------------------------- #

PUBLISH_BLOCK_PRICE = "price_claim_without_source"
PUBLISH_BLOCK_DATE = "date_claim_without_calendar"
PUBLISH_BLOCK_BOOKING = "booking_claim_without_integration"


@dataclass(slots=True)
class PublishVerdict:
    """Whether this agent/flow may be published, and why not."""

    allowed: bool
    blockers: list[dict[str, str]] = field(default_factory=list)

    def as_dict(self) -> dict[str, Any]:
        return {"allowed": self.allowed, "blockers": list(self.blockers)}


def _iter_strings(value: Any, *, limit: int = 5000) -> Iterable[str]:
    """Every string in a nested config, so a claim hidden in a node is still seen."""
    produced = 0
    stack = [value]
    while stack and produced < limit:
        item = stack.pop()
        if isinstance(item, str):
            produced += 1
            yield item
        elif isinstance(item, dict):
            stack.extend(item.values())
        elif isinstance(item, (list, tuple, set)):
            stack.extend(item)
    return


def check_publish(
    config: Any,
    *,
    has_price_source: bool = False,
    has_calendar_integration: bool = False,
    has_booking_integration: bool = False,
) -> PublishVerdict:
    """Refuse to publish an agent that claims things it cannot back up.

    The check is over the config's *strings*: a prompt, a node's text, an opening
    line. A price in a scripted line with no approved price list behind it is the
    exact sentence that will be spoken to a customer and then disputed, so it
    blocks publishing instead of waiting for the call.
    """
    blockers: list[dict[str, str]] = []
    seen: set[str] = set()

    for text in _iter_strings(config):
        verdict = evaluate_sentence(text, ClaimFacts())
        for reason in verdict.reasons:
            if reason == REASON_PRICE and not has_price_source and PUBLISH_BLOCK_PRICE not in seen:
                seen.add(PUBLISH_BLOCK_PRICE)
                blockers.append(
                    {
                        "code": PUBLISH_BLOCK_PRICE,
                        "detail": "the agent states a price but no price source is attached",
                        "excerpt": text[:200],
                    }
                )
            elif reason == REASON_DATE and not has_calendar_integration and PUBLISH_BLOCK_DATE not in seen:
                seen.add(PUBLISH_BLOCK_DATE)
                blockers.append(
                    {
                        "code": PUBLISH_BLOCK_DATE,
                        "detail": "the agent states a date/time but no calendar integration is connected",
                        "excerpt": text[:200],
                    }
                )
            elif (
                reason == REASON_BOOKED
                and not has_booking_integration
                and PUBLISH_BLOCK_BOOKING not in seen
            ):
                seen.add(PUBLISH_BLOCK_BOOKING)
                blockers.append(
                    {
                        "code": PUBLISH_BLOCK_BOOKING,
                        "detail": "the agent says something is booked but no booking integration is connected",
                        "excerpt": text[:200],
                    }
                )
            elif reason == REASON_PIN and "credential_request" not in seen:
                seen.add("credential_request")
                blockers.append(
                    {
                        "code": "credential_request",
                        "detail": "the agent asks for a PIN/OTP; payments are link-based, never voice",
                        "excerpt": text[:200],
                    }
                )

    return PublishVerdict(allowed=not blockers, blockers=blockers)


async def check_publish_for_tenant(
    session: AsyncSession,
    *,
    tenant_id: uuid.UUID,
    config: Any,
    agent_id: uuid.UUID | None = None,
) -> PublishVerdict:
    """Publish gate with the tenant's real integrations resolved from its rows.

    A tenant that has connected a calendar or a booking provider has the evidence
    a date claim needs; one that has not, does not. Nothing is assumed from the
    price list until a row exists, so the default is "blocked" -- the safe side.
    """
    from sqlalchemy import select

    has_price_source = False
    has_calendar = False
    has_booking = False
    try:
        from app.db.models import KnowledgeDocument

        knowledge = (
            await session.scalars(
                select(KnowledgeDocument.id)
                .where(KnowledgeDocument.tenant_id == tenant_id)
                .limit(1)
            )
        ).first()
        has_price_source = knowledge is not None
    except Exception:  # pragma: no cover - knowledge module is optional in some builds
        has_price_source = False

    try:
        from app.db.integrations_v2_models import IntegrationConnection

        rows = (
            await session.scalars(
                select(IntegrationConnection).where(
                    IntegrationConnection.tenant_id == tenant_id
                )
            )
        ).all()
        kinds = {str(getattr(row, "provider", "")).lower() for row in rows}
        has_calendar = any("calendar" in kind or "google" in kind for kind in kinds)
        has_booking = any("book" in kind or "calend" in kind for kind in kinds)
    except Exception:
        # No integrations module or no rows: the gate stays closed rather than
        # assuming the tenant can honour a date or a booking.
        has_calendar = False
        has_booking = False

    verdict = check_publish(
        config,
        has_price_source=has_price_source,
        has_calendar_integration=has_calendar,
        has_booking_integration=has_booking,
    )
    if agent_id is not None and verdict.blockers:
        from app.auth.service import record_audit
        from app.db.models import AuditAction

        await record_audit(
            session,
            action=AuditAction.PUBLISH_BLOCKED_BY_TRUTH_GATE,
            tenant_id=tenant_id,
            actor_type="system",
            resource_type="agent",
            resource_id=agent_id,
            detail={"blockers": [b["code"] for b in verdict.blockers]},
            commit=False,
        )
    return verdict


def sentence_latency_budget_ms() -> float:
    """The published budget, so a test asserts the same number the code claims."""
    return 50.0


__all__ = [
    "ClaimFacts",
    "ClaimVerdict",
    "GuardDecision",
    "PUBLISH_BLOCK_BOOKING",
    "PUBLISH_BLOCK_DATE",
    "PUBLISH_BLOCK_PRICE",
    "PublishVerdict",
    "REASON_BOOKED",
    "REASON_DATE",
    "REASON_EMPTY",
    "REASON_PIN",
    "REASON_PRICE",
    "SAFE_FALLBACK_BN",
    "SAFE_FALLBACK_EN",
    "audit_transcript",
    "is_bangla",
    "check_publish",
    "check_publish_for_tenant",
    "evaluate_sentence",
    "fallback_for",
    "guard_sentence",
    "sentence_latency_budget_ms",
]
