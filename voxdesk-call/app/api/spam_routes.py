"""P20 spam shield API: allow/block lists, screening events, and reversing a block.

Reading needs COMPLIANCE_READ; every change needs COMPLIANCE_WRITE and is audited by the
service layer. Phone numbers are shown in full to the tenant's own staff, who need them to
decide on a block.
"""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth.dependencies import TenantContext, require_permission
from app.auth.permissions import Permission
from app.db.session import get_session
from app.db.spam_models import BlockedCaller, SpamEvent
from app.spam import shield

router = APIRouter(prefix="/api/spam", tags=["spam"])


class EntryIn(BaseModel):
    phone: str = Field(min_length=6, max_length=32)
    list_kind: Literal["allow", "block"]
    reason: str = Field(default="", max_length=120)


class EntryOut(BaseModel):
    id: uuid.UUID
    phone: str
    list_kind: str
    reason: str
    source: str
    created_at: datetime
    removed_at: datetime | None


class EventOut(BaseModel):
    id: uuid.UUID
    call_sid: str
    from_number: str
    decision: str
    rule: str
    detail: str
    reversed: bool
    created_at: datetime


def _entry_out(row: BlockedCaller) -> EntryOut:
    return EntryOut(
        id=row.id,
        phone=row.phone_e164,
        list_kind=row.list_kind,
        reason=row.reason,
        source=row.source,
        created_at=row.created_at,
        removed_at=row.removed_at,
    )


def _event_out(row: SpamEvent) -> EventOut:
    return EventOut(
        id=row.id,
        call_sid=row.call_sid,
        from_number=row.from_number,
        decision=row.decision,
        rule=row.rule,
        detail=row.detail,
        reversed=row.reversed,
        created_at=row.created_at,
    )


def _refuse(exc: Exception) -> HTTPException:
    return HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail=str(exc))


@router.get("/entries", response_model=list[EntryOut])
async def list_entries(
    ctx: TenantContext = Depends(require_permission(Permission.COMPLIANCE_READ)),
    session: AsyncSession = Depends(get_session),
) -> list[EntryOut]:
    return [_entry_out(r) for r in await shield.list_entries(session, ctx.tenant.id)]


@router.post("/entries", response_model=EntryOut, status_code=status.HTTP_201_CREATED)
async def add_entry(
    payload: EntryIn,
    ctx: TenantContext = Depends(require_permission(Permission.COMPLIANCE_WRITE)),
    session: AsyncSession = Depends(get_session),
) -> EntryOut:
    try:
        row = await shield.add_entry(
            session,
            tenant_id=ctx.tenant.id,
            number=payload.phone,
            list_kind=payload.list_kind,
            reason=payload.reason,
            actor_user_id=ctx.user.id,
        )
    except shield.SpamRefused as exc:
        raise _refuse(exc) from None
    await session.commit()
    return _entry_out(row)


@router.post("/entries/{entry_id}/remove", response_model=EntryOut)
async def remove_entry(
    entry_id: uuid.UUID,
    ctx: TenantContext = Depends(require_permission(Permission.COMPLIANCE_WRITE)),
    session: AsyncSession = Depends(get_session),
) -> EntryOut:
    try:
        row = await shield.remove_entry(session, tenant_id=ctx.tenant.id, entry_id=entry_id, actor_user_id=ctx.user.id)
    except shield.SpamRefused as exc:
        raise _refuse(exc) from None
    await session.commit()
    return _entry_out(row)


@router.get("/events", response_model=list[EventOut])
async def list_events(
    ctx: TenantContext = Depends(require_permission(Permission.COMPLIANCE_READ)),
    session: AsyncSession = Depends(get_session),
) -> list[EventOut]:
    return [_event_out(r) for r in await shield.list_events(session, ctx.tenant.id)]


@router.post("/events/{event_id}/reverse", response_model=EventOut)
async def reverse_event(
    event_id: uuid.UUID,
    ctx: TenantContext = Depends(require_permission(Permission.COMPLIANCE_WRITE)),
    session: AsyncSession = Depends(get_session),
) -> EventOut:
    try:
        row = await shield.reverse_event(session, tenant_id=ctx.tenant.id, event_id=event_id, actor_user_id=ctx.user.id)
    except shield.SpamRefused as exc:
        raise _refuse(exc) from None
    await session.commit()
    return _event_out(row)
