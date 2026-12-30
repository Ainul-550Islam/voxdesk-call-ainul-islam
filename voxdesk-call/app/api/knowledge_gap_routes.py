# File: app/api/knowledge_gap_routes.py — F16: what callers asked and nobody answered
"""Four operator endpoints over the knowledge-gap table.

* ``GET  /api/knowledge-gaps``             — list, newest-asked first (``status`` defaults to ``open``)
* ``GET  /api/knowledge-gaps/summary``     — counts per status plus the loudest three open questions
* ``GET  /api/knowledge-gaps/{id}``        — one gap
* ``POST /api/knowledge-gaps/{id}/status`` — resolve / dismiss / reopen, with an optional note

Two permission levels, for the same reason the knowledge base has two: reading
what callers asked is ``knowledge:read``, while closing a gap is a statement that
the business can now answer it -- ``knowledge:write``. A viewer with read access
sees the backlog; only a writer can declare it handled.

There is **no create endpoint**. Gaps are written by the agent when it fails to
answer, and a hand-written gap would be a support ticket wearing a knowledge
label. There is also no delete: a dismissed gap is history, and deleting it would
erase the evidence that the question keeps coming back.

Nothing here is public, and nothing returns another tenant's gap: a cross-tenant
id is a 404, identical to an id that never existed.
"""

from __future__ import annotations

import uuid
from typing import Any

from fastapi import APIRouter, Depends, Query, status
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth.dependencies import Permission, TenantContext, require_permission
from app.db.session import get_session
from app.knowledge_ops import gaps
from app.knowledge_ops.gaps import KnowledgeGapError

router = APIRouter(tags=["knowledge-gaps"])


class GapStatusRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    status: str = Field(..., min_length=1, max_length=16)
    note: str = Field(default="", max_length=gaps.MAX_NOTE_CHARS)


def _error(exc: KnowledgeGapError) -> JSONResponse:
    body = {"code": exc.code, "message": exc.message}
    return JSONResponse(
        status_code=exc.status_code, content={"detail": body, "error": body}
    )


def _gap_id(raw: str) -> uuid.UUID:
    try:
        return uuid.UUID(raw)
    except (ValueError, AttributeError, TypeError):
        raise KnowledgeGapError(
            gaps.GAP_NOT_FOUND, "no such gap", status_code=404
        ) from None


@router.get("/api/knowledge-gaps")
async def list_gaps(
    status_filter: str | None = Query(
        default=gaps.GAP_STATUS_OPEN,
        alias="status",
        description="open (default), resolved, dismissed, or all",
    ),
    limit: int = Query(default=gaps.DEFAULT_LIST_LIMIT, ge=1, le=gaps.MAX_LIST_LIMIT),
    offset: int = Query(default=0, ge=0),
    ctx: TenantContext = Depends(require_permission(Permission.KNOWLEDGE_READ)),
    session: AsyncSession = Depends(get_session),
) -> Any:
    """The backlog, tenant-scoped. ``?status=all`` includes closed gaps."""
    try:
        rows = await gaps.list_gaps(
            session,
            tenant_id=ctx.tenant.id,
            status=status_filter,
            limit=limit,
            offset=offset,
        )
    except KnowledgeGapError as exc:
        return _error(exc)
    return {
        "gaps": [gaps.serialise(row) for row in rows],
        "count": len(rows),
        "status": status_filter or "all",
        "limit": limit,
        "offset": offset,
    }


@router.get("/api/knowledge-gaps/summary")
async def gap_summary(
    ctx: TenantContext = Depends(require_permission(Permission.KNOWLEDGE_READ)),
    session: AsyncSession = Depends(get_session),
) -> Any:
    """The headline numbers a knowledge page shows above the list."""
    return await gaps.gap_summary(session, tenant_id=ctx.tenant.id)


@router.get("/api/knowledge-gaps/{gap_id}")
async def get_gap(
    gap_id: str,
    ctx: TenantContext = Depends(require_permission(Permission.KNOWLEDGE_READ)),
    session: AsyncSession = Depends(get_session),
) -> Any:
    try:
        row = await gaps.get_gap(
            session, tenant_id=ctx.tenant.id, gap_id=_gap_id(gap_id)
        )
    except KnowledgeGapError as exc:
        return _error(exc)
    return gaps.serialise(row)


@router.post("/api/knowledge-gaps/{gap_id}/status")
async def set_gap_status(
    gap_id: str,
    payload: GapStatusRequest,
    ctx: TenantContext = Depends(require_permission(Permission.KNOWLEDGE_WRITE)),
    session: AsyncSession = Depends(get_session),
) -> Any:
    """Resolve, dismiss or reopen.

    ``resolved_by`` comes from the authenticated context, never from the body: a
    machine credential with ``knowledge:write`` closes gaps as the credential's
    owner, and cannot sign somebody else's name to the decision.
    """
    try:
        row = await gaps.set_status(
            session,
            tenant_id=ctx.tenant.id,
            gap_id=_gap_id(gap_id),
            status=payload.status,
            resolved_by=getattr(ctx.user, "id", None),
            note=payload.note,
        )
    except KnowledgeGapError as exc:
        return _error(exc)
    return gaps.serialise(row)


@router.get("/api/knowledge-gaps/{gap_id}/answer-hint", status_code=status.HTTP_200_OK)
async def gap_answer_hint(
    gap_id: str,
    ctx: TenantContext = Depends(require_permission(Permission.KNOWLEDGE_READ)),
    session: AsyncSession = Depends(get_session),
) -> Any:
    """What to write, in one line, for this gap.

    It deliberately does **not** generate an answer. A model inventing the
    business's policy on refunds and then having it marked "resolved" is how a
    knowledge base fills with fiction; the operator gets the question, the count
    and a pointer to the document to update.
    """
    try:
        row = await gaps.get_gap(
            session, tenant_id=ctx.tenant.id, gap_id=_gap_id(gap_id)
        )
    except KnowledgeGapError as exc:
        return _error(exc)
    return {
        "id": str(row.id),
        "question": row.question,
        "occurrences": row.occurrences,
        "suggestion": (
            "Add a document (or a one-line fact in the knowledge base) that answers "
            "this question, then mark the gap resolved."
        ),
    }
