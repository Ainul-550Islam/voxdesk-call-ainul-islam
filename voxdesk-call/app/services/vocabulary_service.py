"""Tenant vocabulary: product and person names sent to speech-to-text as boost terms (P13).

Limits here are this platform's own caps, chosen conservatively. They are not
documented provider limits, and no provider's parameter names are invented here.
"""

from __future__ import annotations

import csv
import io
import unicodedata
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.accuracy_models import VocabularyTerm
from app.db.models import AuditAction
from app.agent.providers.boost_support import KEYWORD_BOOST_PROVIDERS
from app.auth.service import record_audit

#: Most terms a tenant may keep. Also the cap sent to the provider per call.
MAX_TERMS_PER_TENANT = 100
MAX_TERM_LENGTH = 64
MAX_IMPORT_ROWS = 500
MIN_BOOST = 1.0
MAX_BOOST = 10.0
DEFAULT_BOOST = 2.0
KINDS = ("product", "person", "place", "other")

#: Providers whose adapter in app/agent/providers/stt_providers.py receives the
#: boosted keyword list. Any other provider gets no boost and the skip is logged.
BOOST_CAPABLE_PROVIDERS = KEYWORD_BOOST_PROVIDERS

_FORBIDDEN_CHARS = set("<>{}[]|\\\"`;")


class VocabularyError(ValueError):
    """A user-facing validation or limit error."""


@dataclass
class ImportResult:
    added: list[str] = field(default_factory=list)
    skipped: list[str] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)


def normalize_term(term: str) -> str:
    return " ".join((term or "").split()).casefold()


def validate_term(term: str) -> str:
    cleaned = " ".join((term or "").split())
    if not cleaned:
        raise VocabularyError("term is empty")
    if len(cleaned) > MAX_TERM_LENGTH:
        raise VocabularyError(f"term is longer than {MAX_TERM_LENGTH} characters")
    if any(unicodedata.category(ch) == "Cc" or ch in _FORBIDDEN_CHARS for ch in cleaned):
        raise VocabularyError("term contains characters that are not allowed")
    return cleaned


def validate_kind(kind: str) -> str:
    value = (kind or "other").strip().lower()
    if value not in KINDS:
        raise VocabularyError(f"kind must be one of {', '.join(KINDS)}")
    return value


def validate_boost(boost: float | None) -> float:
    if boost is None:
        return DEFAULT_BOOST
    value = float(boost)
    if not MIN_BOOST <= value <= MAX_BOOST:
        raise VocabularyError(f"boost must be between {MIN_BOOST:g} and {MAX_BOOST:g}")
    return value


async def list_terms(session: AsyncSession, tenant_id: uuid.UUID) -> list[VocabularyTerm]:
    rows = await session.execute(
        select(VocabularyTerm)
        .where(VocabularyTerm.tenant_id == tenant_id)
        .order_by(VocabularyTerm.term)
    )
    return list(rows.scalars().all())


async def _count(session: AsyncSession, tenant_id: uuid.UUID) -> int:
    return int(
        (
            await session.execute(
                select(func.count()).select_from(VocabularyTerm).where(VocabularyTerm.tenant_id == tenant_id)
            )
        ).scalar_one()
    )


async def add_term(
    session: AsyncSession,
    *,
    tenant_id: uuid.UUID,
    term: str,
    kind: str = "other",
    boost: float | None = None,
    actor_user_id: uuid.UUID | None = None,
    commit: bool = True,
) -> VocabularyTerm:
    cleaned = validate_term(term)
    normalized = normalize_term(cleaned)
    row = VocabularyTerm(
        tenant_id=tenant_id,
        term=cleaned,
        normalized_term=normalized,
        kind=validate_kind(kind),
        boost=validate_boost(boost),
        created_by_user_id=actor_user_id,
        created_at=datetime.now(timezone.utc),
    )
    existing = (
        await session.execute(
            select(VocabularyTerm.id).where(
                VocabularyTerm.tenant_id == tenant_id,
                VocabularyTerm.normalized_term == normalized,
            )
        )
    ).scalar_one_or_none()
    if existing is not None:
        raise VocabularyError(f"'{cleaned}' is already in the vocabulary")
    if await _count(session, tenant_id) >= MAX_TERMS_PER_TENANT:
        raise VocabularyError(f"a vocabulary can hold at most {MAX_TERMS_PER_TENANT} terms")

    session.add(row)
    await session.flush()
    await record_audit(
        session,
        action=AuditAction.GOVERNANCE_EVENT,
        tenant_id=tenant_id,
        actor_user_id=actor_user_id,
        event_type="vocabulary.term_added",
        resource_type="vocabulary_term",
        resource_id=row.id,
        detail={"kind": row.kind, "boost": row.boost},
        commit=False,
    )
    if commit:
        await session.commit()
    return row


async def remove_term(
    session: AsyncSession,
    *,
    tenant_id: uuid.UUID,
    term_id: uuid.UUID,
    actor_user_id: uuid.UUID | None = None,
    commit: bool = True,
) -> bool:
    row = (
        await session.execute(
            select(VocabularyTerm).where(
                VocabularyTerm.id == term_id, VocabularyTerm.tenant_id == tenant_id
            )
        )
    ).scalar_one_or_none()
    if row is None:
        return False
    await session.delete(row)
    await session.flush()
    await record_audit(
        session,
        action=AuditAction.GOVERNANCE_EVENT,
        tenant_id=tenant_id,
        actor_user_id=actor_user_id,
        event_type="vocabulary.term_removed",
        resource_type="vocabulary_term",
        resource_id=term_id,
        detail={},
        commit=False,
    )
    if commit:
        await session.commit()
    return True


async def import_csv(
    session: AsyncSession,
    *,
    tenant_id: uuid.UUID,
    text: str,
    actor_user_id: uuid.UUID | None = None,
) -> ImportResult:
    """Import ``term[,kind[,boost]]`` rows. A header row is accepted and ignored.

    Each row is validated on its own; a bad row is reported and the rest still go in.
    The whole import is refused when it would exceed the tenant's term limit.
    """
    result = ImportResult()
    reader = csv.reader(io.StringIO(text or ""))
    rows = [row for row in reader if any(cell.strip() for cell in row)]
    if rows and rows[0] and rows[0][0].strip().lower() in {"term", "name", "word"}:
        rows = rows[1:]
    if len(rows) > MAX_IMPORT_ROWS:
        raise VocabularyError(f"an import can hold at most {MAX_IMPORT_ROWS} rows")

    existing = {
        t.normalized_term
        for t in await list_terms(session, tenant_id)
    }
    current = len(existing)
    pending: list[tuple[str, str, float]] = []
    for line_no, row in enumerate(rows, start=1):
        try:
            term = validate_term(row[0])
            kind = validate_kind(row[1]) if len(row) > 1 and row[1].strip() else "other"
            boost = validate_boost(float(row[2])) if len(row) > 2 and row[2].strip() else DEFAULT_BOOST
        except (VocabularyError, ValueError) as exc:
            result.errors.append(f"row {line_no}: {exc}")
            continue
        normalized = normalize_term(term)
        if normalized in existing:
            result.skipped.append(term)
            continue
        existing.add(normalized)
        pending.append((term, kind, boost))

    if current + len(pending) > MAX_TERMS_PER_TENANT:
        raise VocabularyError(
            f"this import would exceed the {MAX_TERMS_PER_TENANT}-term limit "
            f"({current} kept, {len(pending)} new)"
        )

    for term, kind, boost in pending:
        await add_term(
            session,
            tenant_id=tenant_id,
            term=term,
            kind=kind,
            boost=boost,
            actor_user_id=actor_user_id,
            commit=False,
        )
        result.added.append(term)
    await session.commit()
    return result


async def boost_terms_for_tenant(
    session: AsyncSession,
    tenant_id: uuid.UUID,
    *,
    limit: int = MAX_TERMS_PER_TENANT,
) -> list[tuple[str, float]]:
    """``[(term, boost), ...]`` for the STT adapter, capped at ``limit``."""
    rows = await list_terms(session, tenant_id)
    return [(row.term, float(row.boost)) for row in rows[: max(0, limit)]]
