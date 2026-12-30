# File: app/knowledge_ops/gaps.py — F16: the questions nobody could answer
"""Record, list and resolve knowledge gaps, with the PII removed before storage.

The recording side runs on the live voice path, so every function here obeys the
same two rules as retrieval: it never raises, and it never lets a storage problem
change what the caller hears. A gap that cannot be logged is a lost improvement,
not a dropped call.

Redaction is **not** a second redactor. The platform already has one canonical
implementation (`app/gdpr/redact.py`: e-mail, SSN, Luhn-valid cards, phones) and
a second copy would drift. This module calls it and adds exactly one thing it
does not cover: a Bangladesh mobile number written the way a caller says it,
``01712345678``, with no country code and no grouping. That gap is real — the
canonical regexes want E.164 or 3-3-4 grouping — and it is the number most
likely to appear in a Dhaka call.
"""

from __future__ import annotations

import hashlib
import re
import uuid
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Sequence

from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.logging import log
from app.db.knowledge_gap_models import (
    GAP_STATUS_DISMISSED,
    GAP_STATUS_OPEN,
    GAP_STATUS_RESOLVED,
    GAP_STATUSES,
    KnowledgeGap,
)
from app.gdpr.redact import TOKEN_PHONE, redact as canonical_redact

#: Longest question kept. A caller monologue is not a question, and the column's
#: job is to name the missing document, not to store a transcript.
MAX_QUESTION_CHARS = 500
#: Longest resolution note. The column is 500 too; refusing is friendlier than
#: truncating an operator's own words silently.
MAX_NOTE_CHARS = 500
CHANNELS = ("voice", "chat")

DEFAULT_LIST_LIMIT = 50
MAX_LIST_LIMIT = 200

GAP_NOT_FOUND = "KNOWLEDGE_GAP_NOT_FOUND"
GAP_STATUS_INVALID = "KNOWLEDGE_GAP_STATUS_INVALID"
GAP_NOTE_TOO_LONG = "KNOWLEDGE_GAP_NOTE_TOO_LONG"
GAP_QUESTION_EMPTY = "KNOWLEDGE_GAP_QUESTION_EMPTY"
GAP_ALREADY_IN_STATE = "KNOWLEDGE_GAP_ALREADY_IN_STATE"
GAP_LIMIT_INVALID = "KNOWLEDGE_GAP_LIMIT_INVALID"


class KnowledgeGapError(Exception):
    """A refused request, carrying the code the API returns verbatim."""

    def __init__(self, code: str, message: str, status_code: int = 422) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.status_code = status_code


# ------------------------------------------------------------- redaction ---

#: A Bangladesh mobile number in local form: 013-019 followed by eight digits.
#: Deliberately anchored on the operator prefixes rather than "any 11 digits',
#: so an order number is not mangled into a phone token.
_BD_MOBILE = re.compile(r"(?<![\d+])01[3-9]\d{8}(?!\d)")
#: The same number with the country code, with or without a plus, allowing the
#: single separators people type between groups ("+880 1712 345678").
_BD_COUNTRY = re.compile(
    r"(?<![\d+])(?:\+?880)[\s-]?1[3-9]\d{2}[\s-]?\d{6}(?![\d])"
)
#: Control characters have no business in a stored question and break JSON.
_CONTROL = re.compile(r"[\u0000-\u001f\u007f]")
_WHITESPACE = re.compile(r"\s+")
#: What is left of punctuation once a question is normalised for hashing. The
#: hash must ignore "Do you take Bkash?" vs "do you take bkash", not the words.
_PUNCTUATION = re.compile(r"[^\w\s]", re.UNICODE)


@dataclass(frozen=True)
class RedactedQuestion:
    text: str
    kinds: tuple[str, ...]
    truncated: bool

    @property
    def hash(self) -> str:
        return question_hash(self.text)


def redact_question(text: str | None) -> RedactedQuestion:
    """Redact, flatten and cap a caller's question. Never raises."""
    raw = _CONTROL.sub(" ", text or "")
    result = canonical_redact(raw)
    cleaned = result.text
    kinds = list(result.kinds)
    for pattern in (_BD_COUNTRY, _BD_MOBILE):
        cleaned, hits = pattern.subn(TOKEN_PHONE, cleaned)
        if hits:
            kinds.append("phone")
    cleaned = _WHITESPACE.sub(" ", cleaned).strip()
    truncated = len(cleaned) > MAX_QUESTION_CHARS
    if truncated:
        cleaned = cleaned[:MAX_QUESTION_CHARS].rstrip()
    return RedactedQuestion(
        text=cleaned,
        kinds=tuple(dict.fromkeys(kinds)),
        truncated=truncated,
    )


def normalise_for_hash(text: str) -> str:
    """Case- and punctuation-insensitive form, so near-identical questions merge."""
    return _WHITESPACE.sub(" ", _PUNCTUATION.sub(" ", (text or "").lower())).strip()


def question_hash(text: str) -> str:
    return hashlib.sha256(normalise_for_hash(text).encode("utf-8")).hexdigest()


async def _safe_rollback(session: AsyncSession) -> None:
    """Roll back without letting a broken connection escape.

    A closed or dead session raises from `rollback()` too, and this function is
    called from an `except` block on the live call path -- a second exception
    there would reach the caller.
    """
    try:
        await session.rollback()
    except Exception as exc:  # noqa: BLE001 - a dead session cannot be rescued
        log.warning("knowledge_gap.rollback_failed", error=type(exc).__name__[:80])


def _now() -> datetime:
    return datetime.now(timezone.utc)


# ------------------------------------------------------------- recording ---


async def record_gap(
    session: AsyncSession,
    *,
    tenant_id: uuid.UUID,
    question: str | None,
    call_id: uuid.UUID | None = None,
    agent_id: uuid.UUID | None = None,
    locale: str | None = None,
    channel: str = "voice",
) -> KnowledgeGap | None:
    """Record an unanswered question, merging it into an existing gap.

    Returns the row, or None when there was nothing to record (empty after
    redaction) or the write failed. It does **not** raise: the caller is a live
    phone call, and a bookkeeping failure must not become a dropped line.
    """
    redacted = redact_question(question)
    if not redacted.text:
        log.debug("knowledge_gap.skipped_empty", tenant_id=str(tenant_id))
        return None

    safe_channel = channel if channel in CHANNELS else "voice"
    digest = redacted.hash
    now = _now()

    try:
        existing = await session.scalar(
            select(KnowledgeGap).where(
                KnowledgeGap.tenant_id == tenant_id,
                KnowledgeGap.question_hash == digest,
            )
        )
        if existing is not None:
            existing.occurrences += 1
            existing.last_seen_at = now
            if call_id is not None:
                existing.last_call_id = call_id
            if locale:
                existing.locale = locale
            # A resolved gap that a caller hits again was not really resolved:
            # the answer never reached the knowledge base. Reopen it and keep the
            # note as context for the second attempt.
            if existing.status != GAP_STATUS_OPEN:
                existing.status = GAP_STATUS_OPEN
                existing.resolved_at = None
                existing.resolved_by = None
                log.info(
                    "knowledge_gap.reopened",
                    tenant_id=str(tenant_id),
                    gap_id=str(existing.id),
                    occurrences=existing.occurrences,
                )
            await session.commit()
            return existing

        row = KnowledgeGap(
            tenant_id=tenant_id,
            question=redacted.text,
            question_hash=digest,
            occurrences=1,
            status=GAP_STATUS_OPEN,
            channel=safe_channel,
            locale=locale,
            last_call_id=call_id,
            agent_id=agent_id,
            first_seen_at=now,
            last_seen_at=now,
        )
        session.add(row)
        await session.commit()
        log.info(
            "knowledge_gap.recorded",
            tenant_id=str(tenant_id),
            gap_id=str(row.id),
            pii_kinds=list(redacted.kinds),
            truncated=redacted.truncated,
        )
        return row
    except IntegrityError:
        # Two callers asked the same new question at the same moment and the
        # unique constraint caught the loser. Roll back and merge into the winner
        # instead of losing the occurrence.
        await _safe_rollback(session)
        try:
            winner = await session.scalar(
                select(KnowledgeGap).where(
                    KnowledgeGap.tenant_id == tenant_id,
                    KnowledgeGap.question_hash == digest,
                )
            )
            if winner is None:
                return None
            winner.occurrences += 1
            winner.last_seen_at = now
            if call_id is not None:
                winner.last_call_id = call_id
            await session.commit()
            return winner
        except Exception as exc:  # noqa: BLE001 - best effort by design
            await _safe_rollback(session)
            log.warning("knowledge_gap.merge_failed", error=str(exc)[:200])
            return None
    except Exception as exc:  # noqa: BLE001 - never break the call path
        await _safe_rollback(session)
        log.warning(
            "knowledge_gap.record_failed",
            tenant_id=str(tenant_id),
            error=f"{type(exc).__name__}: {exc}"[:200],
        )
        return None


# --------------------------------------------------------------- reading ---


def _status_filter(status: str | None) -> tuple[list[Any], str]:
    if status in (None, "", "all"):
        return [], "all"
    if status not in GAP_STATUSES:
        raise KnowledgeGapError(
            GAP_STATUS_INVALID,
            f"status must be one of {', '.join(GAP_STATUSES)} or 'all'",
        )
    return [KnowledgeGap.status == status], status


async def list_gaps(
    session: AsyncSession,
    *,
    tenant_id: uuid.UUID,
    status: str | None = GAP_STATUS_OPEN,
    limit: int = DEFAULT_LIST_LIMIT,
    offset: int = 0,
) -> list[KnowledgeGap]:
    """Newest-asked first, then most-asked. Tenant-scoped by construction."""
    if limit < 1 or limit > MAX_LIST_LIMIT:
        raise KnowledgeGapError(
            GAP_LIMIT_INVALID, f"limit must be between 1 and {MAX_LIST_LIMIT}"
        )
    if offset < 0:
        raise KnowledgeGapError(GAP_LIMIT_INVALID, "offset must be zero or greater")
    filters, _ = _status_filter(status)
    query = (
        select(KnowledgeGap)
        .where(KnowledgeGap.tenant_id == tenant_id, *filters)
        .order_by(KnowledgeGap.last_seen_at.desc(), KnowledgeGap.occurrences.desc())
        .limit(limit)
        .offset(offset)
    )
    return list((await session.execute(query)).scalars().all())


async def gap_summary(session: AsyncSession, *, tenant_id: uuid.UUID) -> dict[str, Any]:
    """Counts per status plus the three most-asked open questions."""
    rows = (
        await session.execute(
            select(KnowledgeGap.status, func.count(), func.sum(KnowledgeGap.occurrences))
            .where(KnowledgeGap.tenant_id == tenant_id)
            .group_by(KnowledgeGap.status)
        )
    ).all()
    by_status = {GAP_STATUS_OPEN: 0, GAP_STATUS_RESOLVED: 0, GAP_STATUS_DISMISSED: 0}
    occurrences = {GAP_STATUS_OPEN: 0, GAP_STATUS_RESOLVED: 0, GAP_STATUS_DISMISSED: 0}
    for status, count, total in rows:
        if status in by_status:
            by_status[status] = int(count or 0)
            occurrences[status] = int(total or 0)

    top = (
        await session.execute(
            select(KnowledgeGap)
            .where(
                KnowledgeGap.tenant_id == tenant_id,
                KnowledgeGap.status == GAP_STATUS_OPEN,
            )
            .order_by(KnowledgeGap.occurrences.desc(), KnowledgeGap.last_seen_at.desc())
            .limit(3)
        )
    ).scalars().all()

    return {
        "by_status": by_status,
        "occurrences": occurrences,
        "open_total": by_status[GAP_STATUS_OPEN],
        "asked_total": sum(occurrences.values()),
        "top_open": [
            {
                "id": str(row.id),
                "question": row.question,
                "occurrences": row.occurrences,
                "last_seen_at": row.last_seen_at,
            }
            for row in top
        ],
    }


async def get_gap(
    session: AsyncSession, *, tenant_id: uuid.UUID, gap_id: uuid.UUID
) -> KnowledgeGap:
    row = await session.scalar(
        select(KnowledgeGap).where(
            KnowledgeGap.tenant_id == tenant_id, KnowledgeGap.id == gap_id
        )
    )
    if row is None:
        # Cross-tenant ids are indistinguishable from absent ones on purpose: a
        # 403 would confirm that another tenant has a gap with this id.
        raise KnowledgeGapError(GAP_NOT_FOUND, "no such gap", status_code=404)
    return row


async def set_status(
    session: AsyncSession,
    *,
    tenant_id: uuid.UUID,
    gap_id: uuid.UUID,
    status: str,
    resolved_by: uuid.UUID | None = None,
    note: str | None = None,
) -> KnowledgeGap:
    """Resolve, dismiss or reopen a gap.

    ``resolved`` and ``dismissed`` both end the gap's life; only ``open`` brings
    it back. Asking for the state a gap is already in is a 409 rather than a
    silent success, because the caller (an operator's click, or a retried
    request) is telling us something that is not true.
    """
    if status not in GAP_STATUSES:
        raise KnowledgeGapError(
            GAP_STATUS_INVALID, f"status must be one of {', '.join(GAP_STATUSES)}"
        )
    text = (note or "").strip()
    if len(text) > MAX_NOTE_CHARS:
        raise KnowledgeGapError(
            GAP_NOTE_TOO_LONG, f"note must be at most {MAX_NOTE_CHARS} characters"
        )

    row = await get_gap(session, tenant_id=tenant_id, gap_id=gap_id)
    if row.status == status:
        raise KnowledgeGapError(
            GAP_ALREADY_IN_STATE,
            f"gap is already {status}",
            status_code=409,
        )

    row.status = status
    if status == GAP_STATUS_OPEN:
        row.resolved_at = None
        row.resolved_by = None
        # The note is kept: "we resolved this in March but it came back" is
        # exactly the history the next person needs.
    else:
        row.resolved_at = _now()
        row.resolved_by = resolved_by
        if text:
            row.resolution_note = text
    await session.commit()
    log.info(
        "knowledge_gap.status_changed",
        tenant_id=str(tenant_id),
        gap_id=str(row.id),
        status=status,
    )
    return row


def serialise(row: KnowledgeGap) -> dict[str, Any]:
    """The wire shape. No tenant id, no hash, no internal counters beyond these."""
    return {
        "id": str(row.id),
        "question": row.question,
        "occurrences": row.occurrences,
        "status": row.status,
        "channel": row.channel,
        "locale": row.locale,
        "last_call_id": str(row.last_call_id) if row.last_call_id else None,
        "agent_id": str(row.agent_id) if row.agent_id else None,
        "first_seen_at": row.first_seen_at,
        "last_seen_at": row.last_seen_at,
        "resolved_at": row.resolved_at,
        "resolution_note": row.resolution_note,
    }


def top_questions(rows: Sequence[KnowledgeGap], *, limit: int = 5) -> list[dict[str, Any]]:
    """Convenience for a caller that has rows in hand and wants the loudest ones."""
    ordered = sorted(rows, key=lambda row: (-row.occurrences, -row.last_seen_at.timestamp()))
    return [
        {"question": row.question, "occurrences": row.occurrences} for row in ordered[:limit]
    ]
