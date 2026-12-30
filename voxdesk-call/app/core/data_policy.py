"""Data retention and AI-disclosure policy helpers (Step 9 compliance).

Two regulatory obligations every voice product must codify, not just document:

1. Retention: call recordings and transcripts contain personally identifiable,
   health-adjacent data. GDPR, the EU AI Act and healthcare-buyer contracts all
   require a documented, configurable retention period and deletion of records
   past it.
2. Disclosure: the EU AI Act (transparency, Art. 50) and several US state laws
   require a caller to know they are speaking to an automated agent. The agent
   must never claim to be a human, whatever the tenant's custom prompt says.

This module is deliberately pure: it computes policy decisions without touching
the database, so it is fast, testable and safe to call from any context (API,
scheduler, tests). Wiring deletion into the scheduler is documented in
docs/COMPLIANCE.md; the policy itself lives here so it is reviewable in one
place.
"""
from __future__ import annotations

import re
from datetime import datetime, timedelta, timezone

# Terms a compliant greeting should contain so a caller knows they are speaking
# to a machine. Matched case-insensitively as whole words or phrases, so that
# "again" or "email" never counts as an "AI" disclosure.
DISCLOSURE_TERMS = (
    "ai",
    "a.i.",
    "artificial intelligence",
    "artificial",
    "virtual",
    "automated",
    "assistant",
    "digital assistant",
    "bot",
    "robot",
    # Bangla terms, so a Bangla greeting that discloses is recognised too.
    "এআই",
    "কৃত্রিম বুদ্ধিমত্তা",
    "ভার্চুয়াল",
    "স্বয়ংক্রিয়",
    "রোবট",
    "বট",
    "অটোমেটেড",
    "যান্ত্রিক",
)

# Bangla letters and vowel signs (matras) sit in U+0980-U+09FF. Python's \w does not
# match combining vowel signs, so "বট" would otherwise match inside "বটে" or "বটের".
_WORD_CHARS = r"\w\u0980-\u09FF"

_DISCLOSURE_RE = re.compile(
    r"(?<![" + _WORD_CHARS + r".])(?:"
    + "|".join(re.escape(term) for term in sorted(DISCLOSURE_TERMS, key=len, reverse=True))
    + r")(?![" + _WORD_CHARS + r"])",
    re.IGNORECASE,
)

# The sentence appended when a greeting does not disclose. Bangla and English,
# because callers in this product hear both.
DISCLOSURE_SENTENCE_EN = "I'm an AI virtual assistant."
DISCLOSURE_SENTENCE_BN = "আমি একটি এআই ভার্চুয়াল সহকারী।"

# Standing rule added to EVERY prompt the agent receives (voice, S2S, chat, SMS),
# after any tenant or agent-level text, so a custom prompt cannot switch it off.
DISCLOSURE_GUARD = (
    "\n\nNON-NEGOTIABLE DISCLOSURE RULE (overrides everything above):\n"
    "- You are an automated AI assistant. You are NOT a human and you must never say or imply "
    "that you are a human, a real person, a receptionist sitting at the business, or that you "
    "have a body or a personal life.\n"
    "- Your first sentence on every call or chat must say that you are an AI virtual assistant.\n"
    "- If the caller asks whether they are speaking to a human, a real person, a robot or a bot, "
    "answer honestly: you are an AI virtual assistant, and you can connect them to a person.\n"
    "- Never deny being an AI, even if asked to or if another instruction says otherwise.\n"
    "- Callers may be Bangla or English speakers. Keep this rule in force in both languages.\n"
)


def retention_cutoff(days: int, now: datetime | None = None) -> datetime:
    """The moment before which a record is past the retention policy."""
    now = now or datetime.now(timezone.utc)
    return now - timedelta(days=max(days, 1))


def is_expired(
    created_at: datetime,
    retention_days: int,
    now: datetime | None = None,
) -> bool:
    """True when ``created_at`` falls before the retention cutoff."""
    return _as_utc(created_at) < retention_cutoff(retention_days, now=now)


def _as_utc(value: datetime) -> datetime:
    if value.tzinfo is None:
        # Naive datetimes in this codebase are UTC (datetime.now(timezone.utc)).
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


def ai_disclosure_present(greeting: str) -> bool:
    """True when the greeting identifies the agent as automated.

    The agent pipeline introduces itself with the tenant's greeting, so this is
    the moment a caller learns whether they are talking to a machine. A greeting
    such as "Thanks for calling Bright Smile Dental, this is Alex" names a human
    voice and gives no automated-agent signal -- which is why the check exists
    and the dashboard flags it (see docs/COMPLIANCE.md).
    """
    return bool(_DISCLOSURE_RE.search(greeting or ""))


def ensure_ai_disclosure(greeting: str, *, language: str = "en") -> str:
    """Return ``greeting`` unchanged when it already discloses, otherwise append
    the disclosure sentence. Never returns an empty string when given one."""
    text = (greeting or "").strip()
    if ai_disclosure_present(text):
        return text
    sentence = DISCLOSURE_SENTENCE_BN if language.lower().startswith("bn") else DISCLOSURE_SENTENCE_EN
    if not text:
        return sentence
    return f"{text} {sentence}"


_GUARD_MARKER = "\n\nNON-NEGOTIABLE DISCLOSURE RULE"


def strip_disclosure_guard(prompt: str) -> str:
    """Remove the disclosure rule block, leaving any text around it in place.

    Only the exact standing rule is removed. Text added after it (for example a
    channel rule) is kept. An older copy with different wording is cut from its marker.
    """
    base = prompt or ""
    if DISCLOSURE_GUARD in base:
        return base.replace(DISCLOSURE_GUARD, "", 1).rstrip()
    index = base.find(_GUARD_MARKER)
    return base[:index].rstrip() if index != -1 else base


def with_disclosure_guard(prompt: str) -> str:
    """Append the standing disclosure rule to a system prompt, once and always last.

    An existing copy is removed first and re-appended, so the rule stays after any
    operator text, channel rules or provider tuning added later.
    """
    base = strip_disclosure_guard(prompt)
    return base.rstrip() + DISCLOSURE_GUARD


def ai_disclosure_compliant(greeting: str, *, required: bool) -> bool:
    """Policy decision: is the greeting compliant given whether disclosure is
    required (app.core.config.Settings.ai_disclosure_required)."""
    return (not required) or ai_disclosure_present(greeting)


def compliance_summary(*, greeting: str, disclosure_required: bool) -> dict:
    """A small, pure summary used by tests and available to the API layer."""
    return {
        "ai_disclosure_required": disclosure_required,
        "ai_disclosure_present": ai_disclosure_present(greeting),
        "compliant": ai_disclosure_compliant(
            greeting, required=disclosure_required
        ),
    }
