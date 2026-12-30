# File: app/api/caller_block_routes.py — F9: tenant-scoped caller blocking
"""Manage the numbers this tenant refuses to answer.

Four operator endpoints, all tenant-scoped and all permissioned:

* ``POST   /api/caller-blocks``          — block a number (**409** if it is already blocked)
* ``GET    /api/caller-blocks``          — list, newest first; released rows hidden by default
* ``GET    /api/caller-blocks/check``    — "would this number be refused right now?"
* ``DELETE /api/caller-blocks/{id}``     — release the number (the row is kept as history)

Why blocking is ``call:write`` and not ``compliance:write``: a caller block changes
what the phone system *does* with a ringing call. Regulatory DNC entries live in a
separate table and a separate permission (``compliance:write``) because releasing
one is a legal decision this endpoint must never be able to make.

``check`` takes the number as a query parameter rather than a path segment. A path
segment would have to carry ``+`` and ``+`` in a path is a space unless every client
remembers to percent-encode it; the one place this is easy to get silently wrong is
the place an operator would paste a number from a call log.

Nothing here is public: there is no anonymous "is my number blocked" endpoint, because
it would be a free lookup service for whether a business has blocked you.
"""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any

from fastapi import APIRouter, Depends, Query, status
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth.dependencies import Permission, TenantContext, require_permission
from app.db.session import get_session
from app.telephony import caller_block as blocks
from app.telephony.caller_block import CallerBlockError

router = APIRouter(tags=["caller-blocks"])


class CallerBlockCreateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    phone: str = Field(..., min_length=1, max_length=40)
    reason: str = Field(default="", max_length=blocks.MAX_REASON_LENGTH)
    #: Optional end of the block. Because most blocks are temporary, this is a
    #: first-class field rather than a cron job's problem.
    expires_at: datetime | None = None


def _error(exc: CallerBlockError) -> JSONResponse:
    body = {"code": exc.code, "message": exc.message}
    return JSONResponse(status_code=exc.status_code, content={"detail": body, "error": body})


@router.post("/api/caller-blocks", status_code=status.HTTP_201_CREATED)
async def create_caller_block(
    payload: CallerBlockCreateRequest,
    ctx: TenantContext = Depends(require_permission(Permission.CALL_WRITE)),
    session: AsyncSession = Depends(get_session),
) -> Any:
    """Block one caller for this tenant.

    ``source`` is derived from how the request authenticated: a machine credential
    writes ``api``, a person writes ``manual``. A caller-supplied ``source`` would
    let an API key label its own blocks as an operator's decision.
    """
    source = "api" if ctx.api_key_id is not None else "manual"
    try:
        row, created = await blocks.create_block(
            session,
            ctx.tenant.id,
            phone=payload.phone,
            reason=payload.reason,
            source=source,
            expires_at=payload.expires_at,
            created_by=ctx.user_id,
        )
        await session.commit()
    except CallerBlockError as exc:
        await session.rollback()
        return _error(exc)
    body = blocks.view(row)
    body["created"] = created            # False means a previously released row was reactivated
    return body


@router.get("/api/caller-blocks")
async def list_caller_blocks(
    include_released: bool = Query(default=False),
    limit: int = Query(default=blocks.DEFAULT_LIST_LIMIT, ge=1, le=blocks.MAX_LIST_LIMIT),
    offset: int = Query(default=0, ge=0),
    ctx: TenantContext = Depends(require_permission(Permission.CALL_READ)),
    session: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    """List this tenant's blocks, newest first.

    Expired rows are listed (``state: "expired"``, ``effective: false``) because
    they are history; released rows are hidden unless ``include_released=true``.
    """
    rows, total = await blocks.list_blocks(
        session,
        ctx.tenant.id,
        include_released=bool(include_released),
        limit=limit,
        offset=offset,
    )
    return {
        "items": [blocks.view(row) for row in rows],
        "count": len(rows),
        "total": total,
        "include_released": bool(include_released),
        "limit": limit,
        "offset": offset,
    }


@router.get("/api/caller-blocks/check")
async def check_caller_block(
    phone: str = Query(..., min_length=1, max_length=40),
    ctx: TenantContext = Depends(require_permission(Permission.CALL_READ)),
    session: AsyncSession = Depends(get_session),
) -> Any:
    """Would this number be refused by the call path right now?

    Answers the exact question the inbound handler asks, through the same function,
    so the UI cannot drift from the enforcement. ``expired`` distinguishes "was
    blocked and lapsed" from "never blocked".
    """
    try:
        normalised = blocks.normalise_caller(phone)
    except CallerBlockError as exc:
        return _error(exc)
    verdict = await blocks.is_blocked(session, ctx.tenant.id, normalised)
    return {
        "phone_e164": normalised,
        "blocked": verdict.blocked,
        "expired": verdict.expired,
        "reason": verdict.reason,
        "block_id": str(verdict.block_id) if verdict.block_id else None,
        "expires_at": verdict.expires_at.isoformat() if verdict.expires_at else None,
    }


@router.delete("/api/caller-blocks/{block_id}")
async def release_caller_block(
    block_id: uuid.UUID,
    ctx: TenantContext = Depends(require_permission(Permission.CALL_WRITE)),
    session: AsyncSession = Depends(get_session),
) -> Any:
    """Release a caller. The next call from that number is answered again."""
    try:
        row = await blocks.release_block(
            session, ctx.tenant.id, block_id, released_by=ctx.user_id
        )
        await session.commit()
    except CallerBlockError as exc:
        await session.rollback()
        return _error(exc)
    return blocks.view(row)
