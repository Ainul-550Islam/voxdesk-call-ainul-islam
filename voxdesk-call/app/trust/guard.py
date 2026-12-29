"""The Truth Guard: nothing unsupported reaches the caller's ear.

:mod:`app.trust.claims` says what a sentence claims; :mod:`app.trust.evidence`
says what this call has actually established and where from. This module is the
decision between them, and the two places it is enforced:

* **Voice** — :class:`TruthGuardProcessor`, a pipecat ``FrameProcessor`` that sits
  between the LLM and ``GovernedSpeech``/TTS. It edits a ``TextFrame`` in place
  before a single sample is synthesised, so a withheld price is never spoken at
  all. An unsupported sentence is replaced by a fixed, language-matched fallback
  ("Let me confirm that and get back to you.") — not by a corrected number, and
  not by silence, because silence on a phone line reads as a dropped call.
* **Text channels** — :meth:`TruthGuard.check_text` for SMS/WhatsApp/web chat,
  where the reply is one string returned from the turn.

Every withheld sentence is counted and, when a persistence hook is supplied,
written to ``claim_checks`` with the reason and the evidence sources that were
considered — the same table :mod:`app.trust.truth_gate` writes, so an operator
reads one ledger rather than two.

Failure policy, stated once: if the guard itself raises, the sentence is withheld
and replaced with the fallback. A broken guard must not become a free pass for an
invented price; a caller hearing "let me confirm that" is a recoverable moment,
a caller hearing the wrong fee is not.
"""
from __future__ import annotations

import time
import uuid
from dataclasses import dataclass
from typing import Any, Awaitable, Callable, Iterable

from pipecat.frames.frames import TextFrame
from pipecat.processors.frame_processor import FrameDirection, FrameProcessor

from app.core.logging import log
from app.trust.claims import Claim, extract_claims, split_sentences
from app.trust.evidence import CallEvidence, EvidenceLedger, EvidenceItem
from app.trust.truth_gate import SAFE_FALLBACK_BN, SAFE_FALLBACK_EN, is_bangla

#: Pin/OTP requests are refused in every language and by every path. A sentence
#: asking for a credential is never spoken, whatever the evidence says.
_CREDENTIAL_MARKERS = (
    "pin",
    "otp",
    "one time password",
    "one-time password",
    "cvv",
    "card number",
    "পিন",
    "ওটিপি",
    "কার্ড নম্বর",
)
_CREDENTIAL_ASK = (
    "say", "tell", "give", "read", "share", "provide", "confirm",
    "বলুন", "বলবেন", "দিন", "দিবেন", "পাঠান", "জানান", "শেয়ার",
)

REASON_UNSUPPORTED = "claim_not_sourced"
REASON_CREDENTIAL = "pin_or_otp_request"
REASON_GUARD_ERROR = "guard_error"


@dataclass(frozen=True, slots=True)
class SentenceVerdict:
    """One sentence, what it claimed, and what may be said instead."""

    sentence: str
    allowed: bool
    claims: tuple[Claim, ...] = ()
    unsupported: tuple[Claim, ...] = ()
    reasons: tuple[str, ...] = ()
    sources: tuple[str, ...] = ()
    latency_ms: float = 0.0

    @property
    def blocked(self) -> bool:
        return not self.allowed

    def as_dict(self) -> dict[str, Any]:
        return {
            "sentence": self.sentence,
            "allowed": self.allowed,
            "claims": [claim.as_dict() for claim in self.claims],
            "unsupported": [claim.as_dict() for claim in self.unsupported],
            "reasons": list(self.reasons),
            "sources": list(self.sources),
            "latency_ms": self.latency_ms,
        }


@dataclass(slots=True)
class GuardOutcome:
    """The whole turn: the text that may be spoken, and what was withheld."""

    spoken: str
    verdicts: tuple[SentenceVerdict, ...] = ()
    evidence: CallEvidence | None = None
    latency_ms: float = 0.0

    @property
    def withheld(self) -> tuple[SentenceVerdict, ...]:
        return tuple(verdict for verdict in self.verdicts if verdict.blocked)

    @property
    def clean(self) -> bool:
        return not self.withheld

    def as_dict(self) -> dict[str, Any]:
        return {
            "spoken": self.spoken,
            "withheld": [verdict.as_dict() for verdict in self.withheld],
            "sources": list(self.evidence.sources) if self.evidence else [],
            "latency_ms": self.latency_ms,
        }


def _asks_for_credential(sentence: str) -> bool:
    lowered = sentence.lower()
    if not any(marker in lowered for marker in _CREDENTIAL_MARKERS):
        return False
    # "We never ask for your PIN or OTP" is reassurance, not a request. A request
    # pairs the word with an imperative.
    return any(verb in lowered for verb in _CREDENTIAL_ASK)


def _fallback(sentence: str) -> str:
    return SAFE_FALLBACK_BN if is_bangla(sentence) else SAFE_FALLBACK_EN


@dataclass
class TruthGuard:
    """Checks sentences against the evidence, and nothing else.

    No I/O of its own: the evidence comes in, the verdicts go out. That is what
    makes the same decision reachable from the live pipeline, from the text
    agent, from a replay of a stored transcript, and from a test.
    """

    #: Called with each *withheld* verdict so the caller can persist it. Async or
    #: sync; failures are logged and swallowed — the guard's job is the text.
    on_withheld: Callable[[SentenceVerdict], Awaitable[None] | None] | None = None
    max_withheld_ratio: float = 1.0

    def check_sentence(self, sentence: str, evidence: CallEvidence | None) -> SentenceVerdict:
        started = time.perf_counter()
        text = (sentence or "").strip()
        if not text:
            return SentenceVerdict(sentence="", allowed=True, latency_ms=0.0)

        if _asks_for_credential(text):
            return SentenceVerdict(
                sentence=text,
                allowed=False,
                reasons=(REASON_CREDENTIAL,),
                latency_ms=round((time.perf_counter() - started) * 1000.0, 3),
            )

        claims = tuple(extract_claims(text))
        if not claims:
            # Chit-chat and questions carry no checkable claim and pass untouched.
            return SentenceVerdict(
                sentence=text,
                allowed=True,
                latency_ms=round((time.perf_counter() - started) * 1000.0, 3),
            )

        granted = evidence or CallEvidence()
        unsupported = tuple(granted.unsupported(claims))
        return SentenceVerdict(
            sentence=text,
            allowed=not unsupported,
            claims=claims,
            unsupported=unsupported,
            reasons=(REASON_UNSUPPORTED,) if unsupported else (),
            sources=granted.sources,
            latency_ms=round((time.perf_counter() - started) * 1000.0, 3),
        )

    def check(self, text: str, evidence: CallEvidence | None) -> GuardOutcome:
        """Check a whole reply, sentence by sentence, and rebuild the text."""
        started = time.perf_counter()
        sentences = split_sentences(text) or ([text] if text.strip() else [])
        verdicts: list[SentenceVerdict] = []
        spoken: list[str] = []
        for sentence in sentences:
            try:
                verdict = self.check_sentence(sentence, evidence)
            except Exception as exc:  # a guard bug must fail closed, not open
                log.error("truth_guard.error", error=type(exc).__name__)
                verdict = SentenceVerdict(
                    sentence=sentence,
                    allowed=False,
                    reasons=(REASON_GUARD_ERROR,),
                )
            verdicts.append(verdict)
            spoken.append(sentence if verdict.allowed else _fallback(sentence))
        return GuardOutcome(
            spoken=" ".join(part for part in spoken if part).strip(),
            verdicts=tuple(verdicts),
            evidence=evidence,
            latency_ms=round((time.perf_counter() - started) * 1000.0, 3),
        )

    async def check_and_report(self, text: str, evidence: CallEvidence | None) -> GuardOutcome:
        """:meth:`check`, then hand every withheld verdict to the reporter."""
        outcome = self.check(text, evidence)
        if self.on_withheld is not None:
            for verdict in outcome.withheld:
                try:
                    result = self.on_withheld(verdict)
                    if hasattr(result, "__await__"):
                        await result  # type: ignore[misc]
                except Exception as exc:
                    log.error("truth_guard.report_failed", error=type(exc).__name__)
        return outcome

    async def check_text(self, text: str, evidence: CallEvidence | None) -> str:
        """The text-channel entry point: what may be sent is what is returned."""
        outcome = await self.check_and_report(text, evidence)
        if not outcome.clean:
            log.info(
                "truth_guard.withheld",
                channel="text",
                count=len(outcome.withheld),
                reasons=sorted({reason for verdict in outcome.withheld for reason in verdict.reasons}),
            )
        return outcome.spoken


def guard_text_reply(
    text: str,
    *,
    evidence: CallEvidence | None = None,
    ledger: EvidenceLedger | None = None,
    on_withheld: Callable[[SentenceVerdict], Awaitable[None] | None] | None = None,
) -> GuardOutcome:
    """Convenience for a non-streaming path: check against a ledger or a snapshot."""
    snapshot = evidence if evidence is not None else (ledger.snapshot() if ledger else CallEvidence())
    return TruthGuard(on_withheld=on_withheld).check(text, snapshot)


class TruthGuardProcessor(FrameProcessor):
    """Hold back an unsupported sentence before TTS, in place.

    Position it after the LLM and before ``GovernedSpeech``/the TTS service. The
    frame's ``text`` is rewritten rather than the frame dropped: the TTS still
    says something, and what it says is sourced.
    """

    def __init__(
        self,
        *,
        evidence: CallEvidence | None = None,
        ledger: EvidenceLedger | None = None,
        on_withheld: Callable[[SentenceVerdict], Awaitable[None] | None] | None = None,
        enabled: bool = True,
    ) -> None:
        super().__init__()
        self._evidence = evidence
        self._ledger = ledger
        self._on_withheld = on_withheld
        self._enabled = enabled
        self._guard = TruthGuard(on_withheld=on_withheld)
        #: Counters an operator/dashboard can read without a database round trip.
        self.stats: dict[str, int] = {"frames": 0, "sentences": 0, "withheld": 0}

    def _current_evidence(self) -> CallEvidence:
        if self._ledger is not None:
            return self._ledger.snapshot()
        return self._evidence or CallEvidence()

    def add_evidence(self, items: Iterable[EvidenceItem]) -> None:
        """Accept evidence from a source other than the tool dispatcher."""
        if self._ledger is None:
            self._ledger = EvidenceLedger()
        self._ledger.extend(items)

    async def process_frame(self, frame, direction: FrameDirection):
        await super().process_frame(frame, direction)
        if not self._enabled or not isinstance(frame, TextFrame):
            await self.push_frame(frame, direction)
            return

        text = getattr(frame, "text", "") or ""
        if not text.strip():
            await self.push_frame(frame, direction)
            return

        self.stats["frames"] += 1
        outcome = await self._guard.check_and_report(text, self._current_evidence())
        self.stats["sentences"] += len(outcome.verdicts)
        self.stats["withheld"] += len(outcome.withheld)
        if not outcome.clean:
            log.info(
                "truth_guard.withheld",
                channel="voice",
                count=len(outcome.withheld),
                reasons=sorted({reason for v in outcome.withheld for reason in v.reasons}),
                withheld=len(outcome.withheld),
            )
        frame.text = outcome.spoken
        await self.push_frame(frame, direction)


async def persist_verdict(
    session,
    *,
    tenant_id: uuid.UUID,
    verdict: SentenceVerdict,
    call_id: uuid.UUID | None = None,
    mode: str = "realtime",
) -> Any:
    """Write one withheld sentence to ``claim_checks``.

    The row shape matches :func:`app.trust.truth_gate.guard_sentence` (same table,
    same columns) so the operator ledger does not need to know which of the two
    paths produced it. ``blocked`` is only true for the realtime path: a sentence
    found in a stored transcript was already spoken.
    """
    from app.db.trust_models import ClaimCheck

    row = ClaimCheck(
        tenant_id=tenant_id,
        call_id=call_id,
        mode=mode,
        sentence=verdict.sentence,
        verdict="unsupported",
        reasons=list(verdict.reasons),
        latency_ms=verdict.latency_ms,
        blocked=mode == "realtime",
    )
    session.add(row)
    await session.flush()
    return row


def make_voice_recorder(session, *, tenant_id: uuid.UUID, call_id: uuid.UUID | None = None):
    """The ``on_withheld`` hook the voice pipeline passes to the processor."""

    async def record(verdict: SentenceVerdict) -> None:
        await persist_verdict(session, tenant_id=tenant_id, verdict=verdict, call_id=call_id)

    return record


__all__ = [
    "GuardOutcome",
    "REASON_CREDENTIAL",
    "REASON_GUARD_ERROR",
    "REASON_UNSUPPORTED",
    "SentenceVerdict",
    "TruthGuard",
    "TruthGuardProcessor",
    "guard_text_reply",
    "make_voice_recorder",
    "persist_verdict",
]
