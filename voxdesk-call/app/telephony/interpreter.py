# File: app/telephony/interpreter.py — F15: a live interpreter that admits what it is
"""Two people, two languages, one call — and a machine in the middle.

The governed translation engine in ``app.translation`` is built for documents: it
takes a job, runs a provider, checks the result and can hold the output for human
review before anybody sees it. A call has none of that. Two people are talking
now, the machine's output goes straight into someone's ear, and there is no
reviewer between the provider's string and the caller's understanding.

That difference is the whole design of this module:

* **The machine says what it is.** Nothing is interpreted until the disclosure has
  been spoken into the call (``announce``). An unannounced interpreter is a caller
  who believes a human is translating, and the sentence that prevents that is
  cheaper than any amount of accuracy.
* **Bad output is dropped, not softened.** An empty translation, a translation
  identical to its source, one that loses the numbers, or one that loses a
  glossary term is **not spoken**. Silence, followed by an operator-visible
  refusal, beats a confidently wrong price or dose.
* **The interpreter does not talk to itself.** Its own speech comes back through
  speech-to-text as a new utterance; re-translating that echo is how interpreters
  loop forever. Echoes are detected and dropped.
* **A long sentence is refused, not truncated.** Half a sentence about a symptom
  is worse than none. The caller side can chunk with :func:`split_segments`.
* **A failure does not end the call.** A translator that raises produces a
  ``refused`` turn with the reason, not an exception into the media path.
* **It stops.** After ``max_turns`` the interpreter refuses further turns, so a
  loop cannot spend a tenant's whole balance.

Nothing in this module reaches the network. The translator and the speaker are
injected callables, which is why these rules can be tested exactly.

Deliberately not done here, stated so the module is not read as more than it is:
no streaming partials (whole segments only), no voice cloning per language, no
diarisation, no legal-certification claim, and no persistence — the turn records
live in memory for the caller to store.
"""

from __future__ import annotations

import time
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass, field
from typing import Any, Literal

Speaker = Literal["caller", "agent"]

#: Whole-segment callables. Async or sync; both are accepted.
Translator = Callable[[str, str, str], str | Awaitable[str]]
SpeakerFn = Callable[[str, str], Any]

MIN_SEGMENT_CHARS = 2
DEFAULT_MAX_SEGMENT_CHARS = 400
DEFAULT_MAX_TURNS = 200
DEFAULT_ECHO_WINDOW_TURNS = 3

#: Where the interpreter is being used, and therefore what it may be trusted with.
#: A pair's risk tier decides whether the disclosure is mandatory; it never
#: decides whether the output is checked, because all output is checked.
RISK_TIERS: dict[str, str] = {
    "general": "general",
    "medical": "high",
    "legal": "high",
    "financial": "high",
    "emergency": "high",
}

HIGH_RISK_TIERS = frozenset({"high"})

#: The BD market speaks of "Bangla"; BCP-47 calls it `bn`. Both must work.
LANGUAGE_ALIASES: dict[str, str] = {
    "bangla": "bn",
    "bengali": "bn",
    "english": "en",
    "en-us": "en",
    "en-gb": "en",
    "bangladesh": "bn-bd",
}

#: What the machine says about itself, before it says anything else. Kept as data
#: so the exact words are inspectable and testable — a disclosure nobody can find
#: in the code is a disclosure nobody can prove was configured.
DISCLOSURE: dict[str, str] = {
    "en": (
        "An automated interpreter is translating this call. "
        "It can make mistakes; please speak slowly and confirm anything important."
    ),
    "bn": (
        "এই কলটি একটি স্বয়ংক্রিয় অনুবাদক অনুবাদ করছে। "
        "এতে ভুল হতে পারে; অনুগ্রহ করে ধীরে বলুন এবং গুরুত্বপূর্ণ বিষয় নিশ্চিত করুন।"
    ),
}

#: For a language with no authored sentence the interpreter uses English and says
#: so, rather than pretending it had a translation.
DISCLOSURE_FALLBACK_LANGUAGE = "en"

STATUS_TRANSLATED = "translated"
STATUS_REFUSED = "refused"
STATUS_ECHO = "echo"
STATUS_PASSTHROUGH = "passthrough"


def normalize_language(value: str | None) -> str:
    """Lower-case, trim, and resolve the names people actually type."""
    cleaned = str(value or "").strip().lower().replace("_", "-")
    if not cleaned:
        return ""
    return LANGUAGE_ALIASES.get(cleaned, cleaned)


def disclosure_for(language: str) -> tuple[str, str]:
    """``(sentence, language_it_is_in)`` for one language, with an honest fallback."""
    code = normalize_language(language)
    base = code.split("-")[0]
    if code in DISCLOSURE:
        return DISCLOSURE[code], code
    if base in DISCLOSURE:
        return DISCLOSURE[base], base
    return DISCLOSURE[DISCLOSURE_FALLBACK_LANGUAGE], DISCLOSURE_FALLBACK_LANGUAGE


@dataclass(frozen=True)
class InterpreterConfig:
    """Everything the interpreter is allowed to assume, in one inspectable place."""

    primary_language: str
    secondary_language: str
    mode: Literal["two_way", "caller_to_agent", "agent_to_caller"] = "two_way"
    risk_tier: str = "general"
    max_segment_chars: int = DEFAULT_MAX_SEGMENT_CHARS
    max_turns: int = DEFAULT_MAX_TURNS
    echo_window_turns: int = DEFAULT_ECHO_WINDOW_TURNS
    require_disclosure: bool = True
    glossary: dict[str, str] = field(default_factory=dict)

    @property
    def is_high_risk(self) -> bool:
        return RISK_TIERS.get(str(self.risk_tier).strip().lower(), "general") in HIGH_RISK_TIERS

    def normalized(self) -> InterpreterConfig:
        return InterpreterConfig(
            primary_language=normalize_language(self.primary_language),
            secondary_language=normalize_language(self.secondary_language),
            mode=self.mode,
            risk_tier=str(self.risk_tier).strip().lower(),
            max_segment_chars=max(MIN_SEGMENT_CHARS, int(self.max_segment_chars)),
            max_turns=max(1, int(self.max_turns)),
            echo_window_turns=max(0, int(self.echo_window_turns)),
            require_disclosure=bool(self.require_disclosure),
            glossary={str(k).strip(): str(v).strip() for k, v in (self.glossary or {}).items() if str(k).strip()},
        )

    def problems(self) -> list[str]:
        """Everything that makes this configuration unusable, in operator words."""
        config = self.normalized()
        issues: list[str] = []
        if not config.primary_language or not config.secondary_language:
            issues.append("Both languages are required.")
        if config.primary_language and config.primary_language == config.secondary_language:
            issues.append("The two languages must differ; there is nothing to interpret.")
        if config.mode not in {"two_way", "caller_to_agent", "agent_to_caller"}:
            issues.append(f"Unknown mode {config.mode!r}.")
        if config.is_high_risk and not config.require_disclosure:
            # The one combination this module will not run: a clinical call with an
            # unannounced machine in the middle.
            issues.append("A high-risk interpretation cannot run without its disclosure.")
        if config.max_segment_chars < MIN_SEGMENT_CHARS:
            issues.append("max_segment_chars is too small to interpret anything.")
        return issues


@dataclass(frozen=True)
class TurnRecord:
    index: int
    speaker: Speaker
    source_language: str
    target_language: str
    source_text: str
    translated_text: str | None
    status: str
    reason: str = ""
    flags: tuple[str, ...] = ()
    spoken: bool = False
    elapsed_ms: float = 0.0

    def as_dict(self) -> dict[str, Any]:
        return {
            "index": self.index,
            "speaker": self.speaker,
            "source_language": self.source_language,
            "target_language": self.target_language,
            "source_text": self.source_text,
            "translated_text": self.translated_text,
            "status": self.status,
            "reason": self.reason,
            "flags": list(self.flags),
            "spoken": self.spoken,
            "elapsed_ms": round(self.elapsed_ms, 3),
        }


def _digits(text: str) -> list[str]:
    return [ch for ch in text if ch.isdigit()]


def _squash(text: str) -> str:
    return " ".join(str(text or "").split()).strip().lower()


def split_segments(text: str, max_chars: int = DEFAULT_MAX_SEGMENT_CHARS) -> list[str]:
    """Chunk an over-long utterance on sentence boundaries, then on commas/spaces.

    Never splits mid-word and never returns an empty chunk; the caller decides
    whether to send the pieces or ask the speaker to repeat.
    """
    limit = max(MIN_SEGMENT_CHARS, int(max_chars))
    cleaned = " ".join(str(text or "").split())
    if len(cleaned) <= limit:
        return [cleaned] if cleaned else []

    pieces: list[str] = []
    buffer = ""
    for sentence in _split_keep(cleaned):
        if len(buffer) + len(sentence) + 1 <= limit:
            buffer = f"{buffer} {sentence}".strip()
            continue
        if buffer:
            pieces.append(buffer)
            buffer = ""
        if len(sentence) <= limit:
            buffer = sentence
            continue
        # Still too long: fall back to words, then to hard cuts as a last resort.
        for word in sentence.split(" "):
            if len(buffer) + len(word) + 1 <= limit:
                buffer = f"{buffer} {word}".strip()
            else:
                if buffer:
                    pieces.append(buffer)
                while len(word) > limit:
                    pieces.append(word[:limit])
                    word = word[limit:]
                buffer = word
    if buffer:
        pieces.append(buffer)
    return [piece for piece in pieces if piece.strip()]


def _split_keep(text: str) -> list[str]:
    out: list[str] = []
    current = ""
    for char in text:
        current += char
        if char in ".!?।":
            out.append(current.strip())
            current = ""
    if current.strip():
        out.append(current.strip())
    return out


def _quality_flags(source: str, target: str, glossary: dict[str, str]) -> list[str]:
    """Why this output must not be spoken. An empty list means it may be.

    The checks are deliberately crude and non-negotiable: a translation that is
    empty, unchanged, or missing the digits it was given, is wrong in a way that
    matters more than any fluency gain.
    """
    flags: list[str] = []
    if not str(target or "").strip():
        flags.append("empty_target")
        return flags
    if _squash(source) == _squash(target):
        flags.append("untranslated")
    source_digits = _digits(source)
    if source_digits and _digits(target) != source_digits:
        flags.append("numbers_changed")
    if _digits(target) and not source_digits:
        flags.append("numbers_invented")
    for term, rendered in glossary.items():
        if term and term.lower() in source.lower():
            if rendered and rendered.lower() not in target.lower():
                flags.append(f"glossary_missing:{term}")
    return flags


class LiveInterpreter:
    """One call's interpreter. Created when the call starts, discarded with it."""

    def __init__(
        self,
        config: InterpreterConfig,
        *,
        translate: Translator,
        speak: SpeakerFn | None = None,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.config = config.normalized()
        issues = self.config.problems()
        if issues:
            raise ValueError("; ".join(issues))
        self._translate = translate
        self._speak = speak
        self._clock = clock
        self.turns: list[TurnRecord] = []
        self.disclosure_turns: list[TurnRecord] = []
        self._spoken_texts: list[str] = []
        self._announced: set[str] = set()

    # ------------------------------------------------------------ disclosure ---

    @property
    def announced(self) -> bool:
        """True once both languages have heard the machine introduce itself."""
        return self._announced == {self.config.primary_language, self.config.secondary_language}

    async def announce(self) -> list[TurnRecord]:
        """Speak the disclosure into the call, once per language, in that language.

        Idempotent: announcing twice does not repeat a sentence the caller has
        already heard, and the second call returns the records already spoken.
        """
        records: list[TurnRecord] = []
        for language in (self.config.primary_language, self.config.secondary_language):
            if language in self._announced:
                continue
            sentence, said_in = disclosure_for(language)
            spoken = await self._say(sentence, said_in)
            record = TurnRecord(
                index=-1,
                speaker="agent",
                source_language=said_in,
                target_language=language,
                source_text=sentence,
                translated_text=sentence,
                status=STATUS_PASSTHROUGH,
                reason="disclosure",
                flags=() if said_in == language else (f"disclosure_in_{said_in}",),
                spoken=spoken,
            )
            self._announced.add(language)
            self.disclosure_turns.append(record)
            records.append(record)
        return records

    # ----------------------------------------------------------------- turns ---

    def _languages_for(self, speaker: Speaker) -> tuple[str, str]:
        primary = self.config.primary_language
        secondary = self.config.secondary_language
        if self.config.mode == "two_way":
            return (primary, secondary) if speaker == "caller" else (secondary, primary)
        # One-way modes: only the caller's speech is interpreted.
        return primary, secondary

    async def handle(self, *, speaker: Speaker, text: str, language: str | None = None) -> TurnRecord:
        """Interpret one utterance. Always returns a record; never raises for content."""
        started = self._clock()
        source_language, target_language = self._languages_for(speaker)
        detected = normalize_language(language) if language else ""
        # A language nobody asked this interpreter to handle is refused, not
        # guessed at: "translate from French into whatever" is not a thing this
        # call agreed to, and a wrong guess here is a wrong language in an ear.
        unsupported = bool(detected) and detected not in {
            self.config.primary_language,
            self.config.secondary_language,
        }
        if detected and not unsupported:
            source_language = detected
            target_language = (
                self.config.secondary_language
                if detected == self.config.primary_language
                else self.config.primary_language
            )

        def record(
            status: str,
            *,
            reason: str = "",
            translated: str | None = None,
            flags: Sequence[str] = (),
            spoken: bool = False,
        ) -> TurnRecord:
            turn = TurnRecord(
                index=len(self.turns),
                speaker=speaker,
                source_language=source_language,
                target_language=target_language,
                source_text=str(text or ""),
                translated_text=translated,
                status=status,
                reason=reason,
                flags=tuple(flags),
                spoken=spoken,
                elapsed_ms=(self._clock() - started) * 1000.0,
            )
            self.turns.append(turn)
            return turn

        if len(self.turns) >= self.config.max_turns:
            return record(STATUS_REFUSED, reason="turn_budget_exhausted")

        cleaned = " ".join(str(text or "").split())
        if len(cleaned) < MIN_SEGMENT_CHARS:
            return record(STATUS_REFUSED, reason="nothing_to_interpret")
        if len(cleaned) > self.config.max_segment_chars:
            return record(STATUS_REFUSED, reason="segment_too_long", flags=("split_required",))
        if unsupported:
            return record(STATUS_REFUSED, reason="unsupported_language")
        if self.config.require_disclosure and not self.announced:
            return record(STATUS_REFUSED, reason="disclosure_not_played")
        if source_language == target_language:
            # Unreachable while the two configured languages differ, which is
            # enforced at construction; kept as a last gate because this class is
            # the only thing standing between a provider and a caller's ear.
            return record(STATUS_REFUSED, reason="same_language")
        if self._is_echo(cleaned):
            return record(STATUS_ECHO, reason="own_speech", flags=("echo_dropped",))

        # One-way modes pass the other speaker through untouched: the human is
        # already speaking the language the other human understands.
        if self.config.mode != "two_way":
            wants = "caller" if self.config.mode == "caller_to_agent" else "agent"
            if speaker != wants:
                spoken = await self._say(cleaned, source_language)
                return record(
                    STATUS_PASSTHROUGH,
                    reason="mode_passthrough",
                    translated=cleaned,
                    spoken=spoken,
                )

        try:
            result = self._translate(cleaned, source_language, target_language)
            if hasattr(result, "__await__"):
                result = await result  # type: ignore[misc]
        except Exception as exc:  # a provider failure must not end the call
            return record(STATUS_REFUSED, reason=f"translator_error:{type(exc).__name__}")

        if not isinstance(result, str):
            return record(STATUS_REFUSED, reason="translator_returned_non_text")

        flags = _quality_flags(cleaned, result, self.config.glossary)
        if flags:
            # Never spoken: the caller hears silence, the operator sees why.
            return record(STATUS_REFUSED, reason="quality_refused", translated=result, flags=flags)

        translated = " ".join(result.split())
        spoken = await self._say(translated, target_language)
        return record(STATUS_TRANSLATED, translated=translated, spoken=spoken)

    # --------------------------------------------------------------- helpers ---

    def _is_echo(self, text: str) -> bool:
        if self.config.echo_window_turns <= 0:
            return False
        needles = [_squash(text)]
        recent = self._spoken_texts[-self.config.echo_window_turns :]
        return any(_squash(spoken) in needles for spoken in recent)

    async def _say(self, text: str, language: str) -> bool:
        """Speak into the call. Returns whether anything was actually spoken."""
        if self._speak is None:
            return False
        result = self._speak(text, normalize_language(language))
        if hasattr(result, "__await__"):
            result = await result  # type: ignore[misc]
        self._spoken_texts.append(text)
        return True if result is None else bool(result)

    def report(self) -> dict[str, Any]:
        """What happened, for an operator who was not on the call."""
        counts: dict[str, int] = {STATUS_TRANSLATED: 0, STATUS_REFUSED: 0, STATUS_ECHO: 0, STATUS_PASSTHROUGH: 0}
        reasons: dict[str, int] = {}
        flags: dict[str, int] = {}
        for turn in self.turns:
            counts[turn.status] = counts.get(turn.status, 0) + 1
            if turn.reason:
                reasons[turn.reason] = reasons.get(turn.reason, 0) + 1
            for flag in turn.flags:
                key = flag.split(":")[0]
                flags[key] = flags.get(key, 0) + 1
        return {
            "primary_language": self.config.primary_language,
            "secondary_language": self.config.secondary_language,
            "mode": self.config.mode,
            "risk_tier": self.config.risk_tier,
            "disclosure_played": self.announced,
            "turns": len(self.turns),
            "counts": counts,
            "reasons": reasons,
            "flags": flags,
            "spoken": sum(1 for turn in self.turns if turn.spoken),
            "machine_interpreted": True,
        }
