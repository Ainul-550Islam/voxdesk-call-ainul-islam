"""What a sentence *claims*, pulled out before anything is spoken.

The truth gate in :mod:`app.trust.truth_gate` asks one question of a sentence:
"is the price/date/booking in it sourced?" That is the decision, and it stays
there. This module is the layer under it — it says *which* claims a sentence
makes, in a form another layer can match against evidence.

Why a separate extraction step, rather than more regex inside the gate:

* a claim can be checked against a *different* piece of evidence per kind — a
  price against an approved rate row, a slot against the calendar, "it's done"
  against the tool result that did it;
* quantifiers and percentages ("10% off", "within 3 days", "2 tickets") are just
  as costly to get wrong on a call as a price, and the gate's narrow
  price/date/booking set does not see them;
* the extraction is pure and cheap, so it can be run twice — once before TTS and
  once over a stored transcript for the post-hoc audit — and give the same answer.

Bangla and English are first-class: digits arrive in both scripts (``৫০০`` and
``500`` are the same number), and a claim's kind is the same in either language.
Amounts are normalised to ``1234.00`` so ``৳1,234``, ``1,234 taka`` and
``টাকা ১২৩৪`` all compare equal.
"""
from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass
from enum import Enum
from typing import Iterable

_BN_DIGITS = str.maketrans("০১২৩৪৫৬৭৮৯", "0123456789")
_DIGIT = r"[0-9০-৯]"
_NUMBER = rf"{_DIGIT}+(?:[.,]{_DIGIT}+)*"
DASH = r"[-‑–—]"


class ClaimKind(str, Enum):
    """The kinds of statement a caller can hold the business to."""

    MONEY = "money"
    PERCENT = "percent"
    DATE_TIME = "date_time"
    QUANTITY = "quantity"
    AVAILABILITY = "availability"
    COMPLETION = "completion"


@dataclass(frozen=True, slots=True)
class Claim:
    """One claim, with its surface form and a comparable value."""

    kind: ClaimKind
    text: str            # exactly what the sentence said
    value: str           # comparable key, e.g. "1500.00", "2026-12-27", "yes"
    start: int
    end: int

    def as_dict(self) -> dict[str, object]:
        return {
            "kind": self.kind.value,
            "text": self.text,
            "value": self.value,
            "start": self.start,
            "end": self.end,
        }


def to_ascii_digits(text: str) -> str:
    """Bangla digits to ASCII, everything else untouched."""
    return (text or "").translate(_BN_DIGITS)


def is_bangla(text: str) -> bool:
    """Bengali *letters* only — the taka sign is in the same block, and ৳500 is English."""
    return bool(re.search(r"[\u0985-\u09B9\u09DC-\u09DF\u09F0-\u09F1]", text or ""))


def normalise_amount(text: str) -> str:
    """``৳1,234.5``/``1,234.50 taka``/``টাকা ১২৩৪.৫`` → ``"1234.50"``."""
    cleaned = to_ascii_digits(text or "")
    cleaned = re.sub(r"[^0-9.,]", "", cleaned).replace(",", "")
    if not cleaned:
        return ""
    try:
        return f"{float(cleaned):.2f}"
    except ValueError:
        return cleaned


def normalise_date(text: str) -> str:
    """``2026-12-27``/``27/12/2026``/``২৭ ডিসেম্বর`` → the digits, in one order."""
    cleaned = to_ascii_digits(text or "")
    iso = re.search(r"(\d{4})[-/.](\d{1,2})[-/.](\d{1,2})", cleaned)
    if iso:
        year, month, day = iso.groups()
        return f"{int(year):04d}-{int(month):02d}-{int(day):02d}"
    dmy = re.search(r"(\d{1,2})[-/.](\d{1,2})(?:[-/.](\d{2,4}))?", cleaned)
    if dmy:
        day, month, year = dmy.groups()
        year = year or ""
        if len(year) == 2:
            year = f"20{year}"
        return f"{year}-{int(month):02d}-{int(day):02d}".lstrip("-")
    clock = re.search(r"(\d{1,2})[:.](\d{2})", cleaned)
    if clock:
        hour, minute = clock.groups()
        return f"{int(hour):02d}:{minute}"
    spoken = re.search(r"(\d{1,2})\s*(?:ta|টায়|টার|টায়|টাইমে|o'clock|oclock)", cleaned, re.IGNORECASE)
    if spoken:
        return f"{int(spoken.group(1)):02d}:00"
    return " ".join(cleaned.split()).lower()


# --------------------------------------------------------------- patterns ---
# Each pattern's group(1) is the value; the whole match is the surface form.

_MONEY = (
    re.compile(rf"(?:৳|tk\.?|taka|bdt|টাকা|৳)\s*({_NUMBER})", re.IGNORECASE),
    re.compile(rf"({_NUMBER})\s*(?:৳|tk\b|taka\b|টাকা|bdt\b)", re.IGNORECASE),
    re.compile(
        rf"(?:price|cost|fee|charge|rate|total|মূল্য|দাম|ফি|খরচ|মোট)"
        rf"[^0-9০-৯]{{0,12}}({_NUMBER})",
        re.IGNORECASE,
    ),
    re.compile(rf"\$\s*({_NUMBER})"),
)

_PERCENT = (
    re.compile(rf"({_NUMBER})\s*(?:%|percent\b|per\s?cent\b|শতাংশ|পার্সেন্ট)", re.IGNORECASE),
    re.compile(rf"(?:discount|ছাড়)\D{{0,10}}({_NUMBER})\s*(?:%|percent|শতাংশ)?", re.IGNORECASE),
)

_DATE_TIME = (
    re.compile(rf"({_DIGIT}{{4}}{DASH}{_DIGIT}{{1,2}}{DASH}{_DIGIT}{{1,2}})"),
    re.compile(rf"({_DIGIT}{{1,2}}{DASH}{_DIGIT}{{1,2}}{DASH}{_DIGIT}{{2,4}})"),
    re.compile(rf"({_DIGIT}{{1,2}}[:.]{_DIGIT}{{2}}\s*(?:am|pm|এ|টা)?)", re.IGNORECASE),
    re.compile(rf"({_DIGIT}{{1,2}}\s*(?:ta\b|টায়|টার|টাইমে))", re.IGNORECASE),
    re.compile(
        r"((?:সোম|মঙ্গল|বুধ|বৃহস্পতি|শুক্র|শনি|রবি|mon|tue|wed|thu|fri|sat|sun)"
        r"(?:বার|day|sday|nesday|rsday|urday)?)",
        re.IGNORECASE,
    ),
    re.compile(
        r"(today|tomorrow|tonight|next week|আজ|আগামীকাল|কাল|পরশু|আগামী\s*সপ্তাহে)",
        re.IGNORECASE,
    ),
)

#: A bare "today"/"কাল" is not a scheduling claim — "how are you today?" must not
#: be withheld. It only counts when the sentence is about a time, a visit or a
#: booking, the same rule :mod:`app.trust.truth_gate` uses for relative dates.
_SCHEDULING_CONTEXT = re.compile(
    r"\b(?:book|booking|appoint|slot|schedule|visit|come|arrive|deliver|meet)\w*\b|"
    r"(?:বুক|অ্যাপয়েন্টমেন্ট|স্লট|এসে|আসব|আসতে|ডেলিভারি)",
    re.IGNORECASE,
)

#: Something the availability is *about*. "The 10am slot is free" is a claim; "we
#: are open today" is a business-status pleasantry whose truth lives in the
#: tenant's own knowledge base, and withholding every mention of opening hours
#: would make the guard unusable on the calls it is meant to protect.
_AVAILABILITY_SUBJECT = re.compile(
    r"\b(?:slot|seat|seats|room|table|appointment|ticket|tickets|stock|item|items|"
    r"booking|doctor|service|services|unit|units|piece|pieces|delivery)\b|"
    r"(?:স্লট|সিট|রুম|টেবিল|অ্যাপয়েন্টমেন্ট|টিকিট|স্টক|ডাক্তার|সার্ভিস|পিস)",
    re.IGNORECASE,
)

#: Phrases that are an availability claim on their own, subject or not: nobody
#: says "we are sold out" without meaning it.
_AVAILABILITY_UNAMBIGUOUS = re.compile(
    r"\b(?:in stock|out of stock|sold out|not available|unavailable|no slots?|"
    r"booked up|fully booked)\b|(?:স্টকে নেই|শেষ হয়ে গেছে)",
    re.IGNORECASE,
)

_QUANTITY = (
    re.compile(
        rf"({_NUMBER})\s*(?:টি|টা|পিস|দিন|ঘণ্টা|ঘন্টা|মিনিট|মাস|সপ্তাহ|"
        r"days?|hours?|minutes?|mins?|weeks?|months?|pieces?|pcs|tickets?|seats?|people|persons?)\b",
        re.IGNORECASE,
    ),
    re.compile(rf"({_NUMBER})\s*(?:ti|ta)\b", re.IGNORECASE),
)

_AVAILABILITY_YES = re.compile(
    r"\b(?:available|in stock|free|open|পাওয়া যাবে|খালি আছে|ফাঁকা আছে|আছে|এভেলেবল)\b",
    re.IGNORECASE,
)
_AVAILABILITY_NO = re.compile(
    r"\b(?:not available|unavailable|full|booked up|no slots?|sold out|"
    r"নেই|পাওয়া যাবে না|খালি নেই|ফাঁকা নেই|বুকড|ভর্তি)\b",
    re.IGNORECASE,
)

_COMPLETION = (
    (re.compile(r"\b(?:booked|reserved)\b|বুক\s*(?:হয়েছে|হয়ে\s*গেছে|করা\s*হয়েছে)", re.IGNORECASE), "booked"),
    (re.compile(r"\b(?:confirmed|confirmation)\b|কনফার্ম\s*(?:হয়েছে|হয়ে\s*গেছে)", re.IGNORECASE), "confirmed"),
    (re.compile(r"\b(?:refunded|refund\s+(?:done|issued|processed))\b|রিফান্ড\s*(?:হয়েছে|হয়ে\s*গেছে|দেওয়া\s*হয়েছে)", re.IGNORECASE), "refunded"),
    (re.compile(r"\b(?:paid|payment\s+received)\b|পেমেন্ট\s*(?:হয়েছে|পেয়েছি)|টাকা\s*পেয়েছি", re.IGNORECASE), "paid"),
    (re.compile(r"\b(?:cancelled|canceled)\b|বাতিল\s*(?:হয়েছে|হয়ে\s*গেছে|করা\s*হয়েছে)", re.IGNORECASE), "cancelled"),
    (re.compile(r"\b(?:done|completed|finished|sent)\b|শেষ\s*হয়েছে|পাঠানো\s*হয়েছে|করা\s*হয়েছে", re.IGNORECASE), "done"),
)


def _overlaps(claim: Claim, start: int, end: int) -> bool:
    return claim.start < end and start < claim.end


def _spans(pattern: re.Pattern[str], sentence: str, kind: ClaimKind, normaliser) -> Iterable[Claim]:
    for match in pattern.finditer(sentence):
        raw = match.group(1) if match.lastindex else match.group(0)
        value = normaliser(raw)
        if not value:
            continue
        yield Claim(
            kind=kind,
            text=match.group(0).strip(),
            value=value,
            start=match.start(),
            end=match.end(),
        )


def extract_claims(sentence: str) -> list[Claim]:
    """Every claim in one sentence, in reading order, without duplicates.

    A span already claimed by a *more specific* pattern (a price) is not
    re-reported as a bare quantity: "৳500 for 2 tickets" is one money claim and
    one quantity claim, not three.
    """
    text = unicodedata.normalize("NFKC", sentence or "")
    if not text.strip():
        return []

    claims: list[Claim] = []
    taken: list[tuple[int, int]] = []

    def add(new_claims: Iterable[Claim]) -> None:
        for claim in new_claims:
            # Overlapping spans of the same kind are one claim said once: the
            # "costs ৳1,500" match and the bare "৳1,500" match are not two prices.
            if any(_overlaps(claim, start, end) for start, end in taken):
                continue
            taken.append((claim.start, claim.end))
            claims.append(claim)

    for pattern in _MONEY:
        add(_spans(pattern, text, ClaimKind.MONEY, normalise_amount))
    for pattern in _PERCENT:
        add(_spans(pattern, text, ClaimKind.PERCENT, lambda raw: normalise_amount(raw).rstrip("0").rstrip(".")))
    for pattern in _DATE_TIME[:-1]:
        add(_spans(pattern, text, ClaimKind.DATE_TIME, normalise_date))
    if _SCHEDULING_CONTEXT.search(text):
        add(_spans(_DATE_TIME[-1], text, ClaimKind.DATE_TIME, normalise_date))
    for pattern in _QUANTITY:
        add(_spans(pattern, text, ClaimKind.QUANTITY, lambda raw: normalise_amount(raw).rstrip("0").rstrip(".")))

    # Availability and completion are whole-phrase claims; a match for the
    # negative form also contains the positive one in some phrasings, so the
    # negative is checked first and the span is then taken.
    availability_applies = bool(
        _AVAILABILITY_SUBJECT.search(text) or _AVAILABILITY_UNAMBIGUOUS.search(text)
    )
    if not availability_applies:
        for pattern, value in _COMPLETION:
            for match in pattern.finditer(text):
                claims.append(
                    Claim(ClaimKind.COMPLETION, match.group(0).strip(), value, match.start(), match.end())
                )
        claims.sort(key=lambda claim: (claim.start, claim.kind.value))
        return claims

    for match in _AVAILABILITY_NO.finditer(text):
        claims.append(
            Claim(ClaimKind.AVAILABILITY, match.group(0).strip(), "no", match.start(), match.end())
        )
        taken.append((match.start(), match.end()))
    for match in _AVAILABILITY_YES.finditer(text):
        span = (match.start(), match.end())
        if any(span[0] >= start and span[1] <= end for start, end in taken):
            continue
        claims.append(
            Claim(ClaimKind.AVAILABILITY, match.group(0).strip(), "yes", match.start(), match.end())
        )
        taken.append(span)

    for pattern, value in _COMPLETION:
        for match in pattern.finditer(text):
            claims.append(
                Claim(ClaimKind.COMPLETION, match.group(0).strip(), value, match.start(), match.end())
            )

    claims.sort(key=lambda claim: (claim.start, claim.kind.value))
    return claims


def claim_kinds(sentence: str) -> tuple[ClaimKind, ...]:
    """Distinct kinds, in first-appearance order — for reporting and metrics."""
    seen: list[ClaimKind] = []
    for claim in extract_claims(sentence):
        if claim.kind not in seen:
            seen.append(claim.kind)
    return tuple(seen)


def split_sentences(text: str) -> list[str]:
    """Split on sentence punctuation, keeping the punctuation with its sentence.

    Bangla uses ``।``; a decimal point or an abbreviation must not split, so only
    a terminator followed by space/end counts.
    """
    if not text or not text.strip():
        return []
    parts = re.split(r"(?<=[.!?।])\s+", text.strip())
    return [part for part in parts if part.strip()]


__all__ = [
    "Claim",
    "ClaimKind",
    "claim_kinds",
    "extract_claims",
    "is_bangla",
    "normalise_amount",
    "normalise_date",
    "split_sentences",
    "to_ascii_digits",
]
