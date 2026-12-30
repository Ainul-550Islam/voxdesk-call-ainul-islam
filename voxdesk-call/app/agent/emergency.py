"""Emergency detection, and the one thing an AI must not do about it. F14.

The plan's line is "emergency detection -> warm transfer, BD: 999". Both halves
are here, and so is the part the line leaves out: what this build deliberately
refuses to do.

**The rule this module is built around:** the agent never dials an emergency
service itself. It (a) recognises that the caller may be in danger, (b) tells
them the number to dial *in their own words*, and (c) warm-transfers the call to
the business's human, who can make a judgement the model cannot. There is no
flag to make the adapter dial 999, because a false positive would tie up a
national emergency line with no way to cancel the call -- `phone.normalize`
rejects "999" for the honest reason that it has no country code, and that is the
behaviour this module relies on rather than works around.

Two detection tiers, because the cost of being wrong is asymmetric in both
directions:

* **hard** phrases describe a danger happening now ("he is not breathing",
  "আগুন লেগেছে", "শ্বাস নিতে পারছি না"). They escalate on the first utterance.
* **soft** phrases are words that *may* mean an emergency ("emergency",
  "police", "accident", "হাসপাতাল"). The agent asks one short question first;
  a caller who says "no, no, my appointment is Tuesday" must not be
  transferred to a human at 11pm, and must not be told they are in an
  emergency.

Negation is checked around the matched span, so "there is no emergency, I just
want my appointment" does not escalate. This is a lexicon with a guard, not a
classifier, and it is written down that way in the deliverable.
"""

from __future__ import annotations

import enum
import hashlib
import re
from dataclasses import dataclass
from typing import Any, Awaitable, Callable

from loguru import logger
from pipecat.frames.frames import InterimTranscriptionFrame, TranscriptionFrame
from pipecat.processors.frame_processor import FrameDirection, FrameProcessor

log = logger.bind(module="emergency")

# --------------------------------------------------------------- numbers ---
#
# Exactly one entry, deliberately. Every number here is a claim about a country's
# emergency service; a wrong one sends a person in danger to a stranger. BD is
# the country the plan names, so BD is the country this build asserts. A locale
# whose country is not in this table gets "your local emergency number" -- an
# honest sentence -- rather than a guessed digit string.
EMERGENCY_NUMBERS: dict[str, str] = {"BD": "999"}

#: The country this build speaks for when the caller's locale says nothing --
#: the one the plan names.
DEFAULT_COUNTRY = "BD"


def national_number(country: str | None) -> str | None:
    """The published emergency number for `country`, or None if not asserted."""
    if not country:
        return None
    return EMERGENCY_NUMBERS.get(country.strip().upper())


# -------------------------------------------------------------- detection ---

#: Kinds exist so the reassurance line and the human's briefing can say what this
#: is, without replaying what the caller said.
class EmergencyKind(str, enum.Enum):
    MEDICAL = "medical"
    FIRE = "fire"
    CRIME = "crime"
    SELF_HARM = "self_harm"
    OTHER = "other"


@dataclass(frozen=True)
class _Phrase:
    kind: EmergencyKind
    text: str


def _p(kind: EmergencyKind, *texts: str) -> tuple[_Phrase, ...]:
    return tuple(_Phrase(kind, t) for t in texts)


# Lower-case, whitespace-collapsed matching. Bengali does not have a word-boundary
# convention that Python's ``\b`` respects, so a hard phrase is matched as a
# substring of the normalised text and a soft phrase needs its own guard below.
_HARD_GROUPS: tuple[tuple[_Phrase, ...], ...] = (
    _p(EmergencyKind.MEDICAL,
       "heart attack", "cardiac arrest", "not breathing", "can't breathe",
       "cannot breathe", "cant breathe", "choking", "bleeding heavily",
       "severe bleeding", "unconscious", "overdose", "stroke", "seizure",
       "হার্ট অ্যাটাক", "শ্বাস নিতে পারছি না", "শ্বাস বন্ধ", "নিশ্বাস নিতে পারছি না",
       "অনেক রক্ত", "রক্ত বের হচ্ছে", "অজ্ঞান", "খিঁচুনি", "বুকে ব্যথা"),
    _p(EmergencyKind.FIRE,
       "on fire", "house is burning", "building is burning", "smoke is coming",
       "আগুন লেগেছে", "আগুন লাগছে", "বাড়িতে আগুন", "ধোঁয়া বের হচ্ছে"),
    _p(EmergencyKind.CRIME,
       "armed robbery", "being robbed", "someone is attacking", "attacking me",
       "he has a gun", "she has a gun", "he has a knife", "stabbed",
       "ডাকাতি হচ্ছে", "ডাকাত পড়েছে", "ছুরি", "বন্দুক", "ধর্ষণ", "কেউ আক্রমণ",
       "মারধর করছে"),
    _p(EmergencyKind.SELF_HARM,
       "kill myself", "suicide", "end my life", "want to die",
       "আত্মহত্যা", "মরে যাব", "বাঁচতে চাই না"),
)

_SOFT_GROUPS: tuple[tuple[_Phrase, ...], ...] = (
    _p(EmergencyKind.OTHER,
       "emergency", "urgent", "right now", "accident", "ambulance", "police",
       "hospital", "fire",
       "জরুরি", "ইমার্জেন্সি", "অ্যাম্বুলেন্স", "পুলিশ", "হাসপাতাল", "দুর্ঘটনা", "আগুন"),
)

# Banglish, which is what a Dhaka caller actually says. Kept in the hard tier only
# where the phrase is unambiguous ("shash nite parchi na"); the rest confirms.
_HARD_BANGLISH: tuple[_Phrase, ...] = _p(
    EmergencyKind.MEDICAL,
    "shash nite parchi na", "shash bondho", "buk betha", "onek rokto",
)
_SOFT_BANGLISH: tuple[_Phrase, ...] = _p(
    EmergencyKind.OTHER,
    "agun", "dakat", "churi", "accident", "hospital", "police", "ambulance",
)

def _flatten(groups: tuple[tuple[_Phrase, ...], ...]) -> tuple[_Phrase, ...]:
    return tuple(entry for group in groups for entry in group)


#: The two tiers, flat, hard before soft. Order inside a tier is the declared
#: order, so the first match wins deterministically.
_HARD: tuple[_Phrase, ...] = _flatten(_HARD_GROUPS) + _HARD_BANGLISH
_SOFT: tuple[_Phrase, ...] = _flatten(_SOFT_GROUPS) + _SOFT_BANGLISH

#: Words that invert what follows them ("no emergency", "জরুরি কিছু না").
_NEGATIONS: tuple[str, ...] = (
    "no emergency", "not an emergency", "isn't an emergency", "is not an emergency",
    "no emergency here", "no accident", "nobody is hurt", "no one is hurt",
    "জরুরি কিছু না", "জরুরি না", "ইমার্জেন্সি না", "কিছু হয়নি", "কেউ আহত হয়নি",
    "এখনও কিছু হয়নি", "দরকার নেই",
)

_WHITESPACE = re.compile(r"\s+")


def normalise_text(text: str | None) -> str:
    """Lower-case and collapse whitespace. The only preprocessing detection does."""
    return _WHITESPACE.sub(" ", (text or "").strip().lower())


@dataclass(frozen=True)
class EmergencyMatch:
    """What was recognised -- and, for the log, only the shape of the sentence."""

    kind: EmergencyKind
    phrase: str
    requires_confirmation: bool
    fingerprint: str
    char_count: int

    def as_log_event(self) -> dict[str, Any]:
        """Log payload. Never the caller's words: only kind, hash and length."""
        return {
            "kind": self.kind.value,
            "phrase_source": "hard" if not self.requires_confirmation else "soft",
            "fingerprint": self.fingerprint[:12],
            "char_count": self.char_count,
        }


def fingerprint(text: str) -> str:
    return hashlib.sha256(normalise_text(text).encode("utf-8")).hexdigest()


def _negated(text: str, start: int, end: int) -> bool:
    """True when a negation idiom overlaps the match or sits just before/after it.

    The window spans the matched words themselves because the common English
    form is "no emergency" -- the negation is *inside* the phrase -- and a short
    look-ahead catches the Bangla post-positioned form ("জরুরি কিছু না").
    """
    window = text[max(0, start - 24): min(len(text), end + 16)]
    return any(marker in window for marker in _NEGATIONS)


def detect(text: str | None) -> EmergencyMatch | None:
    """Return the strongest match, hard before soft, or None.

    Deterministic and cheap: a fixed lexicon scanned in order. It runs on every
    accepted caller utterance, so it may not call a model, read the database or
    raise.
    """
    normalised = normalise_text(text)
    if not normalised:
        return None
    char_count = len(normalised)

    for phrases, needs_confirmation in ((_HARD, False), (_SOFT, True)):
        for entry in phrases:
            position = normalised.find(entry.text)
            if position < 0:
                continue
            if _negated(normalised, position, position + len(entry.text)):
                continue
            return EmergencyMatch(
                kind=entry.kind,
                phrase=entry.text,
                requires_confirmation=needs_confirmation,
                fingerprint=fingerprint(normalised),
                char_count=char_count,
            )
    return None


# ---------------------------------------------------------------- wording ---

_ASK_CONFIRM = {
    "bn": "আপনি কি এখনই জরুরি সাহায্য চাইছেন? হ্যাঁ বা না বলুন।",
    "en": "Are you in an emergency right now? Please say yes or no.",
}

_NUMBER_LINE = {
    "bn": "দয়া করে এখনই {number} নম্বরে ফোন করুন। আমি আপনাকে আমাদের একজন মানুষের সাথে সংযোগ দিচ্ছি।",
    "en": "Please call {number} right now. I am connecting you to one of our people.",
}

_NO_NUMBER_LINE = {
    "bn": "দয়া করে এখনই আপনার এলাকার জরুরি নম্বরে ফোন করুন। আমি আপনাকে আমাদের একজন মানুষের সাথে সংযোগ দিচ্ছি।",
    "en": "Please call your local emergency number right now. I am connecting you to one of our people.",
}

_NO_DESTINATION_LINE = {
    "bn": "আমি এখন একজন মানুষের সাথে সংযোগ দিতে পারছি না। দয়া করে {number} নম্বরে ফোন করুন।",
    "en": "I can't reach a person right now. Please call {number} for help.",
}

_ALREADY_LINE = {
    "bn": "সংযোগ দেওয়া হচ্ছে, একটু অপেক্ষা করুন।",
    "en": "I'm connecting you now. Please hold on.",
}


def locale_key(locale: str | None) -> str:
    return "bn" if (locale or "").strip().lower().startswith("bn") else "en"


def confirm_question(locale: str | None) -> str:
    return _ASK_CONFIRM[locale_key(locale)]


def reassurance_line(
    locale: str | None, *, country: str | None, connected: bool = True
) -> str:
    """What the caller hears. The number is spoken; it is never dialled by us."""
    key = locale_key(locale)
    number = national_number(country)
    if not connected:
        return (
            _NO_DESTINATION_LINE[key].format(number=number)
            if number
            else _NO_NUMBER_LINE[key]
        )
    if number:
        return _NUMBER_LINE[key].format(number=number)
    return _NO_NUMBER_LINE[key]


def already_line(locale: str | None) -> str:
    return _ALREADY_LINE[locale_key(locale)]


# ------------------------------------------------------------------ plan ----

#: Actions a caller-facing layer may take on a match.
ACTION_CONFIRM = "confirm"
ACTION_ESCALATE = "escalate"
ACTION_ALREADY = "already"
ACTION_NO_DESTINATION = "no_destination"


@dataclass(frozen=True)
class EmergencyPlan:
    action: str
    line: str
    destination: str | None = None

    @property
    def should_speak(self) -> bool:
        return bool(self.line)

    def as_dict(self) -> dict[str, Any]:
        return {"action": self.action, "line": self.line, "destination": self.destination}


def plan(
    match: EmergencyMatch,
    *,
    tenant: Any,
    call: Any,
    locale: str | None = None,
    country: str | None = None,
    confirmed: bool = False,
    dialable: Callable[[str | None], bool] | None = None,
) -> EmergencyPlan:
    """Decide what to do about a match, without touching the database.

    `dialable` is injected so this stays a pure function; the service passes
    ``phone.is_valid``. A destination that fails it is treated as absent rather
    than handed to a carrier.
    """
    resolved_locale = locale or getattr(tenant, "language", None)
    resolved_country = country or DEFAULT_COUNTRY
    checks = dialable or (lambda value: bool(value))

    from app.telephony import call_state

    if call_state.is_terminal(getattr(call, "status", None)):
        return EmergencyPlan(
            action=ACTION_NO_DESTINATION,
            line=reassurance_line(
                resolved_locale, country=resolved_country, connected=False
            ),
        )

    from app.telephony.transfer_service import TRANSFER_IN_FLIGHT

    if getattr(call, "transfer_state", None) in TRANSFER_IN_FLIGHT:
        return EmergencyPlan(action=ACTION_ALREADY, line=already_line(resolved_locale))

    if match.requires_confirmation and not confirmed:
        return EmergencyPlan(
            action=ACTION_CONFIRM, line=confirm_question(resolved_locale)
        )

    destination = getattr(tenant, "escalation_number", None)
    if not checks(destination):
        return EmergencyPlan(
            action=ACTION_NO_DESTINATION,
            line=reassurance_line(
                resolved_locale, country=resolved_country, connected=False
            ),
        )
    return EmergencyPlan(
        action=ACTION_ESCALATE,
        line=reassurance_line(resolved_locale, country=resolved_country, connected=True),
        destination=destination,
    )


# ------------------------------------------------------------------ doing ---


async def escalate(
    session: Any,
    *,
    tenant: Any,
    call: Any,
    match: EmergencyMatch,
    locale: str | None = None,
    country: str | None = None,
    confirmed: bool = True,
    telephony_adapter: Any = None,
) -> dict[str, Any]:
    """Warm-transfer the call to the tenant's human and say the number aloud.

    Returns a dict, never raises: this runs inside the media path, where an
    exception is a dropped call rather than a failed request.
    """
    from app.telephony import phone

    resolved_country = country or DEFAULT_COUNTRY
    resolved_locale = locale or getattr(tenant, "language", None)
    decision = plan(
        match,
        tenant=tenant,
        call=call,
        locale=resolved_locale,
        country=resolved_country,
        confirmed=confirmed,
        dialable=phone.is_valid,
    )
    result: dict[str, Any] = decision.as_dict()
    result["kind"] = match.kind.value
    result["ok"] = False

    if decision.action != ACTION_ESCALATE:
        log.info("emergency.not_escalated", action=decision.action, **match.as_log_event())
        return result

    from app.telephony.transfer_service import initiate_warm_transfer

    try:
        transfer = await initiate_warm_transfer(
            session,
            tenant=tenant,
            call=call,
            destination_override=decision.destination,
            reason=f"emergency:{match.kind.value}",
            summary="Caller reported an emergency on the call.",
            transcript_excerpt=None,
            telephony_adapter=telephony_adapter,
        )
    except Exception as exc:  # noqa: BLE001 - media path: report, never raise
        log.warning("emergency.transfer_failed", error=f"{type(exc).__name__}: {exc}"[:200])
        result["error"] = "transfer_failed"
        result["line"] = reassurance_line(
            resolved_locale, country=resolved_country, connected=False
        )
        return result

    if not transfer.get("ok"):
        result["error"] = str(transfer.get("error") or "transfer_refused")
        result["line"] = reassurance_line(
            resolved_locale, country=resolved_country, connected=False
        )
        log.info("emergency.transfer_refused", error=result["error"], **match.as_log_event())
        return result

    result["ok"] = True
    result["transfer"] = {
        "mode": transfer.get("mode"),
        "state": transfer.get("state"),
        "destination": transfer.get("destination"),
    }
    log.info("emergency.escalated", **match.as_log_event())
    return result


# ------------------------------------------------------------- pipeline ----

DetectCallback = Callable[[EmergencyMatch], Awaitable[None]]


class EmergencyWatch(FrameProcessor):
    """A frame processor that listens for an emergency and hands it upward.

    Deliberately not a guardrail: the transcript is *not* dropped, because the
    model should still hear "my father is not breathing" and stop booking
    appointments. This only adds one side effect, once per call.

    It never raises and never withholds a frame: a failure here must not cost the
    caller their call, so every step is wrapped and the frame is pushed onward
    regardless.
    """

    def __init__(self, on_detect: DetectCallback, *, max_escalations: int = 1) -> None:
        super().__init__()
        self._on_detect = on_detect
        self._max = max(0, int(max_escalations))
        self._seen: set[str] = set()
        self._handled = 0

    async def process_frame(self, frame: Any, direction: FrameDirection) -> None:
        await super().process_frame(frame, direction)
        text = getattr(frame, "text", None)
        if (
            isinstance(frame, TranscriptionFrame)
            and not isinstance(frame, InterimTranscriptionFrame)
            and isinstance(text, str)
            and text.strip()
        ):
            try:
                await self._consider(text)
            except Exception as exc:  # noqa: BLE001 - never break the media path
                log.warning("emergency.watch_failed", error=type(exc).__name__[:80])
        await self.push_frame(frame, direction)

    async def _consider(self, text: str) -> None:
        if self._handled >= self._max:
            return
        match = detect(text)
        if match is None or match.fingerprint in self._seen:
            return
        self._seen.add(match.fingerprint)
        if match.requires_confirmation:
            # A soft phrase is not an emergency on its own: the caller is asked,
            # and the answer arrives as another utterance.
            log.info("emergency.soft_hit", **match.as_log_event())
            return
        self._handled += 1
        log.info("emergency.hard_hit", **match.as_log_event())
        await self._on_detect(match)

    @property
    def handled(self) -> int:
        return self._handled


def build_emergency_watch(
    *,
    on_detect: DetectCallback,
    enabled: bool,
    max_escalations: int = 1,
) -> EmergencyWatch | None:
    """None when the feature is off, so the pipeline stays exactly as it was."""
    if not enabled:
        return None
    return EmergencyWatch(on_detect, max_escalations=max_escalations)
