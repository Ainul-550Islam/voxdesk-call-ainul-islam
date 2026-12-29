"""P13: resolve a caller's day on the server, in the business's timezone.

The model must not do calendar arithmetic. Whatever the caller said ("tomorrow",
"Monday", "2027-01-04", "2027-01-04T10:30"), the server turns it into one
absolute local date before anything is read back, confirmed, or written. The
caller then hears that absolute date and confirms it, so the booking matches
what they agreed to.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date, datetime, time
from zoneinfo import ZoneInfo

from app.integrations.calendar import nlp

_BANGLA_DIGITS = str.maketrans("০১২৩৪৫৬৭৮৯", "0123456789")

# Bangla day and weekday words, mapped to the English words the calendar parser knows.
_BANGLA_WORDS = {
    "আজ": "today",
    "আজকে": "today",
    "কাল": "tomorrow",
    "আগামীকাল": "tomorrow",
    "সোমবার": "Monday",
    "মঙ্গলবার": "Tuesday",
    "বুধবার": "Wednesday",
    "বৃহস্পতিবার": "Thursday",
    "শুক্রবার": "Friday",
    "শনিবার": "Saturday",
    "রবিবার": "Sunday",
}

# "সকাল ১০টা" = 10am, "বিকেল ৫টা" = 5pm. A Bangla time-of-day word fixes am or pm.
_BANGLA_TIME_OF_DAY = {
    "সকাল": "am",
    "দুপুর": "pm",
    "বিকাল": "pm",
    "বিকেল": "pm",
    "সন্ধ্যা": "pm",
    "রাত": "pm",
}
_BANGLA_TIME_RE = re.compile(r"(সকাল|দুপুর|বিকাল|বিকেল|সন্ধ্যা|রাত)\s*(\d{1,2})\s*টা")


def to_english_hint(raw: str) -> str:
    """Rewrite Bangla digits, day words and time-of-day phrases into English.

    Deterministic and small on purpose: anything not listed is left as it is, and
    the parser then either resolves it or asks the caller again.
    """
    text = (raw or "").strip().translate(_BANGLA_DIGITS)

    def _time(match: re.Match[str]) -> str:
        word, hour = match.group(1), int(match.group(2))
        meridiem = _BANGLA_TIME_OF_DAY[word]
        if meridiem == "pm" and hour < 12:
            return f"{hour}pm"
        if meridiem == "am" and hour == 12:
            return "12am"
        return f"{hour}{meridiem}"

    text = _BANGLA_TIME_RE.sub(_time, text)
    for word, english in sorted(_BANGLA_WORDS.items(), key=lambda kv: -len(kv[0])):
        text = text.replace(word, english)
    return text


@dataclass(frozen=True)
class ResolvedDay:
    day: date
    at: time | None = None


def resolve_caller_day(
    raw: str | None,
    *,
    timezone_name: str,
    now: datetime,
) -> ResolvedDay | None:
    """Return the absolute local day (and time, when the input carried one).

    Returns ``None`` when the input cannot be resolved to exactly one day. The
    caller must then be asked again rather than guessed at.
    """
    text = to_english_hint(raw or "")
    if not text:
        return None
    zone = ZoneInfo(timezone_name)

    try:
        return ResolvedDay(day=date.fromisoformat(text))
    except ValueError:
        pass

    try:
        moment = datetime.fromisoformat(text)
    except ValueError:
        moment = None
    if moment is not None:
        if moment.tzinfo is not None:
            moment = moment.astimezone(zone).replace(tzinfo=None)
        return ResolvedDay(day=moment.date(), at=moment.time())

    parsed = nlp.parse_request(text, timezone_name=timezone_name, now=now)
    if parsed.is_ambiguous or parsed.day is None:
        return None
    return ResolvedDay(day=parsed.day, at=parsed.at)


def resolved_iso_day(
    raw: str | None,
    *,
    timezone_name: str,
    now: datetime,
) -> str | None:
    """The resolved day as YYYY-MM-DD, or ``None`` when it cannot be resolved."""
    resolved = resolve_caller_day(raw, timezone_name=timezone_name, now=now)
    return resolved.day.isoformat() if resolved else None


def resolved_iso_slot(
    raw: str | None,
    *,
    timezone_name: str,
    now: datetime,
) -> str | None:
    """The resolved day and, when the caller gave one, the time.

    ``YYYY-MM-DDTHH:MM`` when a time is known, otherwise ``YYYY-MM-DD``. This is
    the value a caller must confirm before a booking or reschedule is written, so
    a booking can never go ahead on a day that was confirmed without its time.
    """
    resolved = resolve_caller_day(raw, timezone_name=timezone_name, now=now)
    if resolved is None:
        return None
    if resolved.at is None:
        return resolved.day.isoformat()
    return f"{resolved.day.isoformat()}T{resolved.at.strftime('%H:%M')}"
