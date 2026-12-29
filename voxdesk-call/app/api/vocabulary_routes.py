"""Tenant vocabulary API (P13): product and person names boosted in speech-to-text.

Reads need KNOWLEDGE_READ; writes need KNOWLEDGE_WRITE. The vocabulary is business
content, the same class of data as the knowledge base, so it uses the same roles.
Every write is recorded in the audit ledger by the service layer.
"""

from __future__ import annotations

import uuid
from datetime import datetime

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth.dependencies import TenantContext, require_permission
from app.auth.permissions import Permission
from app.db.session import get_session
from app.services import vocabulary_service as svc
from app.services.vocabulary_service import VocabularyError

router = APIRouter(prefix="/api/vocabulary", tags=["vocabulary"])


class TermIn(BaseModel):
    term: str = Field(min_length=1, max_length=64)
    kind: str = Field(default="other", max_length=16)
    boost: float | None = Field(default=None, ge=svc.MIN_BOOST, le=svc.MAX_BOOST)


class ImportIn(BaseModel):
    csv: str = Field(min_length=1, max_length=20_000)


class TermOut(BaseModel):
    id: uuid.UUID
    term: str
    kind: str
    boost: float
    created_at: datetime


class ImportOut(BaseModel):
    added: list[str]
    skipped: list[str]
    errors: list[str]


def _out(row) -> TermOut:
    return TermOut(
        id=row.id,
        term=row.term,
        kind=row.kind,
        boost=row.boost,
        created_at=row.created_at,
    )


def _bad(exc: VocabularyError) -> HTTPException:
    return HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail=str(exc))


@router.get("/terms", response_model=list[TermOut])
async def list_vocabulary(
    ctx: TenantContext = Depends(require_permission(Permission.KNOWLEDGE_READ)),
    session: AsyncSession = Depends(get_session),
) -> list[TermOut]:
    rows = await svc.list_terms(session, ctx.tenant.id)
    return [_out(r) for r in rows]


@router.post("/terms", response_model=TermOut, status_code=status.HTTP_201_CREATED)
async def add_vocabulary_term(
    payload: TermIn,
    ctx: TenantContext = Depends(require_permission(Permission.KNOWLEDGE_WRITE)),
    session: AsyncSession = Depends(get_session),
) -> TermOut:
    try:
        row = await svc.add_term(
            session,
            tenant_id=ctx.tenant.id,
            term=payload.term,
            kind=payload.kind,
            boost=payload.boost,
            actor_user_id=ctx.user.id,
        )
    except VocabularyError as exc:
        raise _bad(exc) from None
    return _out(row)


@router.delete("/terms/{term_id}", status_code=status.HTTP_204_NO_CONTENT)
async def remove_vocabulary_term(
    term_id: uuid.UUID,
    ctx: TenantContext = Depends(require_permission(Permission.KNOWLEDGE_WRITE)),
    session: AsyncSession = Depends(get_session),
) -> None:
    removed = await svc.remove_term(
        session,
        tenant_id=ctx.tenant.id,
        term_id=term_id,
        actor_user_id=ctx.user.id,
    )
    if not removed:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="term not found")


@router.post("/terms/import", response_model=ImportOut)
async def import_vocabulary(
    payload: ImportIn,
    ctx: TenantContext = Depends(require_permission(Permission.KNOWLEDGE_WRITE)),
    session: AsyncSession = Depends(get_session),
) -> ImportOut:
    try:
        result = await svc.import_csv(
            session,
            tenant_id=ctx.tenant.id,
            text=payload.csv,
            actor_user_id=ctx.user.id,
        )
    except VocabularyError as exc:
        raise _bad(exc) from None
    return ImportOut(added=result.added, skipped=result.skipped, errors=result.errors)
