"""P21 owner digest API: an owner manages their own summary destinations.

Every call is scoped to the signed-in user and their tenant, so one owner cannot see or
verify another owner's destination. Changes are audited by the service layer.
"""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Response, status
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth.dependencies import TenantContext, require_permission
from app.auth.permissions import Permission
from app.db.digest_models import DigestPreference
from app.db.session import get_session
from app.digest import preferences

router = APIRouter(prefix="/api/digest", tags=["digest"])


class PreferenceIn(BaseModel):
    channel: Literal["sms", "whatsapp", "email"]
    destination: str = Field(min_length=3, max_length=320)


class VerifyIn(BaseModel):
    code: str = Field(min_length=6, max_length=6, pattern=r"^\d{6}$")


class EnabledIn(BaseModel):
    enabled: bool


class PreferenceOut(BaseModel):
    id: uuid.UUID
    channel: str
    destination: str
    enabled: bool
    verified: bool
    verified_at: datetime | None
    created_at: datetime


class AddedOut(PreferenceOut):
    code_sent: bool


def _out(row: DigestPreference) -> PreferenceOut:
    return PreferenceOut(
        id=row.id,
        channel=row.channel,
        destination=row.destination,
        enabled=row.enabled,
        verified=row.verified,
        verified_at=row.verified_at,
        created_at=row.created_at,
    )


def _refuse(exc: Exception) -> HTTPException:
    return HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail=str(exc))


@router.get("/preferences", response_model=list[PreferenceOut])
async def list_preferences(
    ctx: TenantContext = Depends(require_permission(Permission.TENANT_READ)),
    session: AsyncSession = Depends(get_session),
) -> list[PreferenceOut]:
    rows = await preferences.list_preferences(session, tenant_id=ctx.tenant.id, user_id=ctx.user.id)
    return [_out(r) for r in rows]


@router.post("/preferences", response_model=AddedOut, status_code=status.HTTP_201_CREATED)
async def add_preference(
    payload: PreferenceIn,
    ctx: TenantContext = Depends(require_permission(Permission.TENANT_UPDATE)),
    session: AsyncSession = Depends(get_session),
) -> AddedOut:
    try:
        row, code_sent = await preferences.add_preference(
            session,
            tenant_id=ctx.tenant.id,
            user_id=ctx.user.id,
            channel=payload.channel,
            destination=payload.destination,
        )
    except preferences.PreferenceRefused as exc:
        raise _refuse(exc) from None
    await session.commit()
    return AddedOut(**_out(row).model_dump(), code_sent=code_sent)


@router.post("/preferences/{pref_id}/verify", response_model=PreferenceOut)
async def verify_preference(
    pref_id: uuid.UUID,
    payload: VerifyIn,
    ctx: TenantContext = Depends(require_permission(Permission.TENANT_UPDATE)),
    session: AsyncSession = Depends(get_session),
) -> PreferenceOut:
    try:
        row = await preferences.verify_preference(
            session, tenant_id=ctx.tenant.id, user_id=ctx.user.id, pref_id=pref_id, code=payload.code
        )
    except preferences.PreferenceRefused as exc:
        # A wrong code must still be counted, so the attempt is saved before the refusal.
        await session.commit()
        raise _refuse(exc) from None
    await session.commit()
    return _out(row)


@router.post("/preferences/{pref_id}/enabled", response_model=PreferenceOut)
async def set_enabled(
    pref_id: uuid.UUID,
    payload: EnabledIn,
    ctx: TenantContext = Depends(require_permission(Permission.TENANT_UPDATE)),
    session: AsyncSession = Depends(get_session),
) -> PreferenceOut:
    try:
        row = await preferences.set_enabled(
            session, tenant_id=ctx.tenant.id, user_id=ctx.user.id, pref_id=pref_id, enabled=payload.enabled
        )
    except preferences.PreferenceRefused as exc:
        raise _refuse(exc) from None
    await session.commit()
    return _out(row)


@router.delete("/preferences/{pref_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_preference(
    pref_id: uuid.UUID,
    ctx: TenantContext = Depends(require_permission(Permission.TENANT_UPDATE)),
    session: AsyncSession = Depends(get_session),
) -> Response:
    try:
        await preferences.delete_preference(session, tenant_id=ctx.tenant.id, user_id=ctx.user.id, pref_id=pref_id)
    except preferences.PreferenceRefused as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from None
    await session.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)
