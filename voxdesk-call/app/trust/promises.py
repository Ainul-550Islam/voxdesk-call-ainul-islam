# File: app/trust/promises.py — Promise Ledger: detect, track, breach, escalate
"""What the agent promised, and whether it was kept (P2).

The ledger is built from the transcript, not from the model's intentions: a
promise is a sentence the caller heard. Detection is deterministic pattern
matching over Bangla and English commitment phrases plus a deadline parser, so
the same transcript always yields the same rows and a test can prove it.

Why patterns and not an LLM call
--------------------------------
* It runs inside the post-call path for every call, with no provider round trip
  and no per-call cost.
* A regex that missed a phrase is a bug you can fix and cover with a test; "the
  model decided not to extract it" is not.
* ``receipts`` quotes the matched span verbatim, so a hallucinated promise is
  impossible by construction.

Deadlines resolve to a naive-UTC ``due_at`` (the schema's convention). A promise
with no resolvable deadline is still recorded -- "we will call you back" with no
time is a promise that must appear in the receipt; it simply cannot breach by
time, and ``scan_tenant`` says so instead of guessing a deadline.

Breaches escalate through the **existing** alert rules: the scan writes the
breach rows, then evaluates the tenant's rules, one of which is the new
``promise_breaches`` metric (registered in ``app.alerts.evaluator.METRICS``).
No second notifier, no second Slack path.
"""

from __future__ import annotations

import hashlib
import re
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any, Iterable, Sequence

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import AuditAction, Turn
from app.db.trust_models import CallPromise
from app.trust.models import PROMISE_STATUSES

try:  # the durable queue is optional at import time (tests, read-only tools)
    from app.jobs.types import JobType
except Exception:  # pragma: no cover - defensive
    JobType = None  # type: ignore[assignment]

BANGLA_DIGITS = str.maketrans("০১২৩৪৫৬৭৮৯", "0123456789")

#: Commitment phrases. Each entry is ``(category, pattern, base confidence)``.
#: Order matters only for tie-breaking; a sentence can carry two categories
#: ("I will call you back tomorrow with the price") and both are recorded.
_EN_PATTERNS: tuple[tuple[str, re.Pattern[str], float], ...] = (
    (
        "callback",
        re.compile(
            r"\b(?:i|we)(?:'ll| will| shall| am going to| are going to)\s+"
            r"(?:call|phone|ring)\s+(?:you|him|her|them)?\s*(?:back)?\b",
            re.IGNORECASE,
        ),
        0.72,
    ),
    (
        "callback",
        re.compile(r"\b(?:someone|a colleague|our team|the agent)\s+will\s+(?:call|contact)\b", re.I),
        0.66,
    ),
    ("follow_up", re.compile(r"\b(?:i|we)(?:'ll| will)\s+(?:get back to you|follow up|reach out)\b", re.I), 0.7),
    ("follow_up", re.compile(r"\b(?:i|we)(?:'ll| will)\s+(?:send|email|share|forward)\b", re.I), 0.68),
    ("refund", re.compile(r"\b(?:refund|reimburse)\b.{0,40}\b(?:will|within|process|issued?)\b", re.I), 0.75),
    ("refund", re.compile(r"\b(?:i|we)(?:'ll| will)\s+(?:refund|reimburse)\b", re.I), 0.8),
    ("quote", re.compile(r"\b(?:i|we)(?:'ll| will)\s+(?:send|share|give)\s+(?:you\s+)?(?:a\s+)?(?:quote|price|estimate)\b", re.I), 0.75),
    ("availability", re.compile(r"\b(?:i|we)(?:'ll| will)\s+(?:check|confirm|reserve|hold)\b.{0,40}\b(?:availability|slot|booking|appointment|seat)\b", re.I), 0.7),
    ("availability", re.compile(r"\b(?:i|we)(?:'ll| will)\s+(?:book|reserve)\b", re.I), 0.78),
)

_BN_PATTERNS: tuple[tuple[str, re.Pattern[str], float], ...] = (
    ("callback", re.compile(r"(?:ফোন|কল)\s*(?:করে|দিয়ে|করে\s*দিয়ে)?\s*(?:জানাব|জানাবো|দেব|দেবো|করব|করবো)"), 0.78),
    ("callback", re.compile(r"(?:আমি|আমরা)\s*(?:আপনাকে|তাকে|ওনাকে)?\s*(?:ফোন|কল)\s*(?:করব|করবো|দেব|দেবো)"), 0.8),
    ("follow_up", re.compile(r"(?:জানিয়ে|পাঠিয়ে|মেইল\s*করে|শেয়ার\s*করে)\s*(?:দেব|দেবো|জানাব|জানাবো)"), 0.7),
    ("follow_up", re.compile(r"(?:যোগাযোগ|ইমেইল|মেইল)\s*(?:করব|করবো|করে\s*জানাব)"), 0.68),
    ("refund", re.compile(r"(?:রিফান্ড|ফেরত)\s*(?:দেব|দেবো|করে\s*দেব|প্রসেস|হয়ে\s*যাবে)"), 0.8),
    ("quote", re.compile(r"(?:দাম|মূল্য|কোটেশন|রেট)\s*(?:জানিয়ে|পাঠিয়ে|বলে)\s*(?:দেব|দেবো|দিচ্ছি)"), 0.72),
    ("availability", re.compile(r"(?:বুকিং|অ্যাপয়েন্টমেন্ট|স্লট)\s*(?:করে|কনফার্ম\s*করে|রাখার\s*ব্যবস্থা)\s*(?:দেব|দেবো|নিচ্ছি)"), 0.76),
    ("availability", re.compile(r"(?:কনফার্ম|বুক)\s*(?:করে|করে\s*দিয়ে)\s*(?:দেব|দেবো|ফেলেছি)"), 0.74),
)

#: Deadline spells. ``(regex, resolver(kind, value, now))`` is overkill; each
#: pattern yields a keyword that :func:`resolve_due` switches on.
_EN_DEADLINE = re.compile(
    r"\b(?P<rel>today|tonight|tomorrow|day after tomorrow|next week|this week)\b"
    r"|\bwithin\s+(?P<n>\d{1,3})\s*(?P<unit>minutes?|hours?|days?|business days?|weeks?)\b"
    r"|\bin\s+(?P<n2>\d{1,3})\s*(?P<unit2>minutes?|hours?|days?|business days?|weeks?)\b"
    r"|\bby\s+(?P<byday>monday|tuesday|wednesday|thursday|friday|saturday|sunday)\b"
    r"|\b(?:at|by)\s+(?P<hour>\d{1,2})(?::(?P<minute>\d{2}))?\s*(?P<ampm>am|pm)\b",
    re.IGNORECASE,
)

_BN_DEADLINE = re.compile(
    r"(?P<rel>আগামীকাল|আজকে|আজ|আগামী\s*সপ্তাহে|এই\s*সপ্তাহে|কাল)"
    r"|(?P<n>[০-৯\d]{1,3})\s*(?P<unit>মিনিট|ঘণ্টা|দিন|কার্যদিবস|সপ্তাহ)\s*(?:ের\s*)?(?:মধ্যে|ভিতরে|এর\s*মধ্যে)"
    r"|(?:(?P<bn_ampm>সকাল|দুপুর|বিকাল|বিকেল|সন্ধ্যা|রাত))\s*(?P<bn_hour>[০-৯\d]{1,2})\s*(?:টা|টায়|টার\s*দিকে)?"
    r"|(?P<byday>সোমবার|মঙ্গলবার|বুধবার|বৃহস্পতিবার|শুক্রবার|শনিবার|রবিবার)",
    re.IGNORECASE,
)

_WEEKDAYS = {
    "monday": 0,
    "tuesday": 1,
    "wednesday": 2,
    "thursday": 3,
    "friday": 4,
    "saturday": 5,
    "sunday": 6,
    "সোমবার": 0,
    "মঙ্গলবার": 1,
    "বুধবার": 2,
    "বৃহস্পতিবার": 3,
    "শুক্রবার": 4,
    "শনিবার": 5,
    "রবিবার": 6,
}

_BN_PERIOD_HOURS = {
    "সকাল": 9,
    "দুপুর": 13,
    "বিকাল": 16,
    "বিকেল": 16,
    "সন্ধ্যা": 18,
    "রাত": 20,
}

#: Sentences that promise nothing but trip a naive verb match.
_NEGATIONS = re.compile(
    r"\b(?:can(?:no|')t|cannot|unable|not able|no need)\b|(?:পারব\s*না|সম্ভব\s*নেই|দিতে\s*পারবো\s*না|করতে\s*পারবো\s*না)",
    re.IGNORECASE,
)


def utcnow() -> datetime:
    """Naive UTC, the convention of every ``DateTime`` column in this schema."""
    return datetime.now(timezone.utc).replace(tzinfo=None)


def as_naive_utc(value: datetime | None) -> datetime | None:
    """Coerce a datetime to the schema's naive-UTC convention.

    Rows written by an older batch (or by a driver that returns tz-aware values)
    would otherwise make a ``due_at < now`` comparison raise. Comparing the two
    forms is a bug, not a feature: drop the offset, keep the instant.
    """
    if value is None:
        return None
    if value.tzinfo is None:
        return value
    return value.astimezone(timezone.utc).replace(tzinfo=None)


@dataclass(slots=True)
class DetectedPromise:
    """One promise found in one sentence."""

    text: str
    quote: str
    category: str
    language: str
    confidence: float
    due_at: datetime | None = None
    turn_index: int | None = None

    def dedupe_key(self, call_id: uuid.UUID) -> str:
        """Stable across re-extraction of the same call."""
        digest = hashlib.sha256(
            f"{self.text.strip()}|{self.category}".encode("utf-8")
        ).hexdigest()[:32]
        return f"{call_id}:{digest}"


@dataclass(slots=True)
class BreachScan:
    """Outcome of one breach scan."""

    marked: list[uuid.UUID] = field(default_factory=list)
    overdue_without_deadline: int = 0
    alert_evaluations: list[Any] = field(default_factory=list)

    @property
    def count(self) -> int:
        return len(self.marked)


# --------------------------------------------------------------------------- #
# deadline resolution
# --------------------------------------------------------------------------- #

def _hours_from_now(now: datetime, amount: int, unit: str) -> datetime:
    unit = unit.lower().rstrip("s")
    if unit.startswith("minute"):
        return now + timedelta(minutes=amount)
    if unit.startswith("hour"):
        return now + timedelta(hours=amount)
    if unit.startswith("business day"):
        # Business days skip weekends; the ledger must not promise a Saturday
        # callback it can never keep.
        remaining = amount
        moment = now
        while remaining:
            moment += timedelta(days=1)
            if moment.weekday() < 5:
                remaining -= 1
        return moment
    if unit.startswith("week"):
        return now + timedelta(weeks=amount)
    return now + timedelta(days=amount)


def _at_local_hour(now: datetime, hour: int, minute: int = 0) -> datetime:
    """Today at ``hour``:``minute`` (UTC), or tomorrow when that time has passed."""
    candidate = now.replace(hour=hour, minute=minute, second=0, microsecond=0)
    if candidate <= now:
        candidate += timedelta(days=1)
    return candidate


_EN_TIME = re.compile(
    r"\b(?:at|by|around)?\s*(\d{1,2})(?::(\d{2}))?\s*(am|pm)\b", re.IGNORECASE
)
_BN_TIME = re.compile(
    r"(সকাল|দুপুর|বিকাল|বিকেল|সন্ধ্যা|রাত)\s*([০-৯\d]{1,2})\s*(?:টা|টায়|টার\s*দিকে)?"
)


def _explicit_time(text: str) -> tuple[int, int] | None:
    """The clock time a sentence names, if it names one.

    Without this, "tomorrow at 11am" would resolve to the 10:00 default and the
    ledger would hold a deadline the caller never agreed to.
    """
    match = _EN_TIME.search(text)
    if match:
        hour = int(match.group(1)) % 12
        if (match.group(3) or "").lower() == "pm":
            hour += 12
        return hour, int(match.group(2) or 0)

    bangla = _BN_TIME.search(text)
    if bangla:
        period = bangla.group(1)
        hour = int(bangla.group(2))
        if hour >= 12:
            return hour, 0
        hour = hour % 12
        if period in ("দুপুর", "বিকাল", "বিকেল", "সন্ধ্যা", "রাত"):
            hour += 12
        return hour, 0
    return None


def resolve_due(text: str, *, now: datetime | None = None) -> datetime | None:
    """Deadline a caller would infer from ``text``, or ``None``.

    ``None`` is a real answer: it means the sentence commits to an action
    without committing to a time, and the scan will not invent one.
    """
    moment = now or utcnow()
    normalised = text.translate(BANGLA_DIGITS)
    explicit = _explicit_time(normalised)

    match = _EN_DEADLINE.search(normalised)
    if match:
        groups = match.groupdict()
        if groups.get("rel"):
            rel = groups["rel"].lower()
            if rel == "today":
                hour, minute = explicit or (18, 0)
                return _at_local_hour(moment, hour, minute)
            if rel == "tonight":
                hour, minute = explicit or (20, 0)
                return _at_local_hour(moment, hour, minute)
            if rel == "tomorrow":
                hour, minute = explicit or (10, 0)
                return (moment + timedelta(days=1)).replace(
                    hour=hour, minute=minute, second=0, microsecond=0
                )
            if rel == "day after tomorrow":
                hour, minute = explicit or (10, 0)
                return (moment + timedelta(days=2)).replace(
                    hour=hour, minute=minute, second=0, microsecond=0
                )
            if rel == "next week":
                return _hours_from_now(moment, 7, "day")
            if rel == "this week":
                days_to_sunday = 6 - moment.weekday()
                return (moment + timedelta(days=max(1, days_to_sunday))).replace(
                    hour=18, minute=0, second=0, microsecond=0
                )
        number = groups.get("n") or groups.get("n2")
        unit = groups.get("unit") or groups.get("unit2")
        if number and unit:
            return _hours_from_now(moment, int(number), unit)
        if groups.get("byday"):
            target = _WEEKDAYS[groups["byday"].lower()]
            delta = (target - moment.weekday()) % 7 or 7
            return (moment + timedelta(days=delta)).replace(
                hour=17, minute=0, second=0, microsecond=0
            )
        if groups.get("hour"):
            hour = int(groups["hour"]) % 12
            if (groups.get("ampm") or "").lower() == "pm":
                hour += 12
            return _at_local_hour(moment, hour, int(groups.get("minute") or 0))

    bn = _BN_DEADLINE.search(normalised)
    if bn:
        groups = bn.groupdict()
        if groups.get("rel"):
            rel = groups["rel"]
            if rel in ("আজ", "আজকে"):
                hour, minute = explicit or (18, 0)
                return _at_local_hour(moment, hour, minute)
            if rel in ("কাল", "আগামীকাল"):
                hour, minute = explicit or (10, 0)
                return (moment + timedelta(days=1)).replace(
                    hour=hour, minute=minute, second=0, microsecond=0
                )
            if "সপ্তাহ" in rel:
                return _hours_from_now(moment, 7, "day")
        if groups.get("n") and groups.get("unit"):
            unit = {"মিনিট": "minute", "ঘণ্টা": "hour", "দিন": "day", "কার্যদিবস": "business day", "সপ্তাহ": "week"}[
                groups["unit"]
            ]
            return _hours_from_now(moment, int(groups["n"]), unit)
        if groups.get("bn_hour"):
            hour, minute = _explicit_time(normalised) or (10, 0)
            return _at_local_hour(moment, max(0, min(23, hour)), minute)
        if groups.get("byday"):
            target = _WEEKDAYS[groups["byday"]]
            delta = (target - moment.weekday()) % 7 or 7
            return (moment + timedelta(days=delta)).replace(
                hour=17, minute=0, second=0, microsecond=0
            )

    return None


# --------------------------------------------------------------------------- #
# detection
# --------------------------------------------------------------------------- #

def _language_of(sentence: str) -> str:
    """``bn`` only for Bengali *letters*: ``৳`` alone does not make a sentence Bangla."""
    from app.trust.truth_gate import is_bangla

    return "bn" if is_bangla(sentence) else "en"


def detect_promises(
    transcript: str | Sequence[Turn] | Iterable[str],
    *,
    now: datetime | None = None,
) -> list[DetectedPromise]:
    """Every promise in a transcript, deterministic and language-tagged."""
    sentences: list[tuple[int | None, str]] = []

    if isinstance(transcript, str):
        for chunk in re.split(r"(?<=[.!?।])\s+|\n+", transcript):
            if chunk.strip():
                sentences.append((None, chunk.strip()))
    else:
        for index, item in enumerate(transcript):
            text = item if isinstance(item, str) else getattr(item, "text", "")
            if text and text.strip():
                sentences.append((index, text.strip()))

    found: list[DetectedPromise] = []
    seen: set[str] = set()
    for turn_index, sentence in sentences:
        if _NEGATIONS.search(sentence):
            # "I couldn't call you back" is not a promise to call back.
            continue
        language = _language_of(sentence)
        patterns = _BN_PATTERNS if language == "bn" else _EN_PATTERNS
        for category, pattern, base in patterns:
            match = pattern.search(sentence)
            if not match:
                continue
            quote = match.group(0).strip()
            due = resolve_due(sentence, now=now)
            confidence = min(0.95, base + (0.18 if due else 0.0))
            key = f"{sentence}|{category}"
            if key in seen:
                continue
            seen.add(key)
            found.append(
                DetectedPromise(
                    text=sentence,
                    quote=quote,
                    category=category,
                    language=language,
                    confidence=round(confidence, 3),
                    due_at=due,
                    turn_index=turn_index,
                )
            )
    return found


async def record_promises(
    session: AsyncSession,
    *,
    tenant_id: uuid.UUID,
    call_id: uuid.UUID,
    detected: Sequence[DetectedPromise],
) -> list[CallPromise]:
    """Insert newly detected promises, idempotently.

    Re-running the extractor for the same call updates ``due_at``/``confidence``
    on the row it already created and never duplicates it.
    """
    if not detected:
        return []

    existing = {
        row.dedupe_key: row
        for row in (
            await session.scalars(
                select(CallPromise).where(
                    CallPromise.tenant_id == tenant_id, CallPromise.call_id == call_id
                )
            )
        ).all()
    }

    rows: list[CallPromise] = []
    for item in detected:
        key = item.dedupe_key(call_id)
        row = existing.get(key)
        if row is None:
            row = CallPromise(
                tenant_id=tenant_id,
                call_id=call_id,
                promise_text=item.text,
                quote=item.quote,
                category=item.category,
                language=item.language,
                due_at=item.due_at,
                confidence=item.confidence,
                turn_index=item.turn_index,
                dedupe_key=key,
                detail={"detector": "patterns/v1"},
            )
            session.add(row)
            existing[key] = row
        else:
            row.promise_text = item.text
            row.quote = item.quote
            row.due_at = item.due_at
            row.confidence = item.confidence
        rows.append(row)
    await session.flush()
    return rows


async def extract_for_call(
    session: AsyncSession,
    *,
    tenant_id: uuid.UUID,
    call_id: uuid.UUID,
    transcript: str | Sequence[Turn] | None = None,
    now: datetime | None = None,
) -> list[CallPromise]:
    """Extract from ``turns`` when no transcript text is supplied."""
    if transcript is None:
        turns = (
            await session.scalars(
                select(Turn).where(Turn.call_id == call_id).order_by(Turn.created_at)
            )
        ).all()
        transcript = list(turns)
    detected = detect_promises(transcript, now=now)
    return await record_promises(
        session, tenant_id=tenant_id, call_id=call_id, detected=detected
    )


# --------------------------------------------------------------------------- #
# status changes, breach scan, escalation
# --------------------------------------------------------------------------- #

async def set_status(
    session: AsyncSession,
    *,
    tenant_id: uuid.UUID,
    promise_id: uuid.UUID,
    status: str,
    note: str = "",
    actor: str = "system",
) -> CallPromise:
    """Move one promise's status, with the audit row written in the same tx."""
    from app.auth.service import record_audit

    if status not in PROMISE_STATUSES:
        raise ValueError(f"unknown promise status {status!r}")
    row = (
        await session.scalars(
            select(CallPromise).where(
                CallPromise.id == promise_id, CallPromise.tenant_id == tenant_id
            )
        )
    ).first()
    if row is None:
        raise LookupError("promise not found in this tenant")

    previous = row.status
    row.status = status
    row.resolution_note = note[:2000]
    now = utcnow()
    if status == "kept":
        row.resolved_at = now
        row.breached_at = None
    elif status == "breached":
        row.breached_at = row.breached_at or now
    elif status in ("cancelled", "disputed"):
        row.resolved_at = now

    await record_audit(
        session,
        action=AuditAction.PROMISE_STATUS_CHANGED,
        tenant_id=tenant_id,
        actor_type="human" if actor != "system" else "system",
        resource_type="call_promise",
        resource_id=row.id,
        detail={
            "from": previous,
            "to": status,
            "actor": actor,
            "note": note[:200],
        },
        commit=False,
    )
    await session.flush()
    return row


async def scan_tenant(
    session: AsyncSession,
    *,
    tenant_id: uuid.UUID,
    now: datetime | None = None,
    alert: bool = True,
) -> BreachScan:
    """Mark overdue promises breached, then let the tenant's alert rules fire.

    A promise whose deadline passed while it was still ``pending`` is breached by
    definition -- nobody said it was kept. Promises without a deadline are
    counted, not marked: the scan cannot know when "we will call you back" became
    late, and pretending otherwise would create false breaches.
    """
    from app.auth.service import record_audit

    moment = as_naive_utc(now) or utcnow()
    result = BreachScan()

    rows = (
        await session.scalars(
            select(CallPromise).where(
                CallPromise.tenant_id == tenant_id,
                CallPromise.status == "pending",
            )
        )
    ).all()

    for row in rows:
        if row.due_at is None:
            result.overdue_without_deadline += 1
            continue
        if as_naive_utc(row.due_at) < moment:
            row.status = "breached"
            row.breached_at = moment
            result.marked.append(row.id)

    if result.marked:
        await record_audit(
            session,
            action=AuditAction.PROMISE_STATUS_CHANGED,
            tenant_id=tenant_id,
            actor_type="system",
            resource_type="call_promise_batch",
            detail={"breached": len(result.marked), "scan_at": moment.isoformat()},
            commit=False,
        )
        await session.flush()

    if alert and result.marked:
        from app.alerts import evaluator

        result.alert_evaluations = await evaluator.evaluate_tenant(
            session, tenant_id, now=moment
        )

    return result


async def promise_breach_count(
    session: AsyncSession, tenant_id: uuid.UUID, *, since: datetime
) -> int:
    """Metric backend for ``promise_breaches`` alert rules."""
    rows = (
        await session.scalars(
            select(CallPromise.id).where(
                CallPromise.tenant_id == tenant_id,
                CallPromise.status == "breached",
                CallPromise.breached_at.is_not(None),
                CallPromise.breached_at >= since,
            )
        )
    ).all()
    return len(rows)


async def enqueue_extraction(
    session: AsyncSession,
    *,
    tenant_id: uuid.UUID,
    call_id: uuid.UUID,
    organization_id: uuid.UUID | None = None,
) -> tuple[Any, bool]:
    """Queue PROMISE_EXTRACT for one call (idempotent per call)."""
    from app.jobs.queue import enqueue

    return await enqueue(
        session,
        tenant_id=tenant_id,
        organization_id=organization_id,
        job_type=JobType.PROMISE_EXTRACT,
        idempotency_key=f"promise.extract:{call_id}",
        payload={"call_id": str(call_id)},
        max_attempts=3,
    )


async def enqueue_breach_scan(
    session: AsyncSession,
    *,
    tenant_id: uuid.UUID,
    organization_id: uuid.UUID | None = None,
    window_minutes: int = 60,
) -> tuple[Any, bool]:
    """Queue PROMISE_BREACH_SCAN; the key is the time bucket, so a scheduler that
    fires twice in one window enqueues one scan."""
    from app.jobs.queue import enqueue

    bucket = int(utcnow().timestamp() // max(60, window_minutes * 60))
    return await enqueue(
        session,
        tenant_id=tenant_id,
        organization_id=organization_id,
        job_type=JobType.PROMISE_BREACH_SCAN,
        idempotency_key=f"promise.breach_scan:{tenant_id}:{bucket}",
        payload={"tenant_id": str(tenant_id)},
        max_attempts=3,
    )


__all__ = [
    "BreachScan",
    "DetectedPromise",
    "detect_promises",
    "enqueue_breach_scan",
    "enqueue_extraction",
    "extract_for_call",
    "promise_breach_count",
    "record_promises",
    "as_naive_utc",
    "resolve_due",
    "scan_tenant",
    "set_status",
    "utcnow",
]
