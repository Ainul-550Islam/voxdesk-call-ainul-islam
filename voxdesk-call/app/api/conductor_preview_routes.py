"""Read-only Conductor previews. No dashboard add or proposal apply endpoint."""
from __future__ import annotations

import uuid
from dataclasses import replace
from datetime import datetime
from typing import Any

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth.dependencies import Permission, TenantContext, require_permission
from app.auth.rbac import has_permission
from app.core.errors import AppError
from app.db.models import Environment
from app.db.session import get_session
from app.environments.membership import resolve as resolve_environment_membership
from app.security.policy import ConductorAction, enforce_conductor_permission
from app.services.conductor_analytics_service import validate_chart_spec
from app.services.conductor_investigate_service import CallFilter, investigate_calls

router = APIRouter()


class InvestigationFilterBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    environment_id: uuid.UUID
    agent_id: uuid.UUID | None = None
    start: datetime | None = None
    end: datetime | None = None
    intent: str | None = Field(default=None, max_length=120)
    disconnection_reason: str | None = Field(default=None, max_length=120)
    limit: int = Field(default=50, ge=1, le=100, strict=True)


class ChartPreviewBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    spec: dict[str, Any]


def _handle_error(exc: AppError) -> None:
    # Do not echo supplied filters, model text or source data in error responses.
    raise HTTPException(status_code=getattr(exc, "status_code", 400), detail="Invalid or unauthorized preview request") from exc


async def _environment_context(session: AsyncSession, ctx: TenantContext, env_id: uuid.UUID) -> TenantContext:
    if ctx.environment_id is not None and ctx.environment_id != env_id:
        raise HTTPException(status_code=403, detail="Environment access denied")
    environment = (await session.execute(select(Environment).where(
        Environment.id == env_id, Environment.tenant_id == ctx.tenant_id,
        Environment.status == "active",
    ))).scalar_one_or_none()
    if environment is None:
        raise HTTPException(status_code=404, detail="Environment not found")
    access = await resolve_environment_membership(session, ctx.user, environment, ctx.tenant)
    if not access.allowed or access.role is None:
        raise HTTPException(status_code=403, detail="Environment access denied")
    scoped = replace(ctx, environment_role=access.role)
    # Tenant custom grants must not override the environment role ceiling.
    for permission in (Permission.CALL_READ_ALL, Permission.TENANT_READ):
        if not has_permission(access.role, permission) or not scoped.can(permission):
            raise HTTPException(status_code=403, detail="Environment access denied")
    return scoped


@router.post("/investigate-filter")
async def investigate_filter_preview(
    payload: InvestigationFilterBody,
    ctx: TenantContext = Depends(require_permission(Permission.CALL_READ_ALL)),
    session: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    """Read-only deterministic sample. No model is called by this endpoint."""
    scoped = await _environment_context(session, ctx, payload.environment_id)
    try:
        enforce_conductor_permission(scoped, ConductorAction.VIEW_CONDUCTOR)
        return await investigate_calls(session, CallFilter(
            tenant_id=ctx.tenant_id, environment_id=payload.environment_id,
            agent_id=payload.agent_id, start=payload.start, end=payload.end,
            intent=payload.intent, disconnection_reason=payload.disconnection_reason, limit=payload.limit,
        ))
    except AppError as exc:
        _handle_error(exc)


@router.post("/analytics/preview")
async def analytics_chart_preview(
    payload: ChartPreviewBody,
    ctx: TenantContext = Depends(require_permission(Permission.ANALYTICS_READ)),
) -> dict[str, Any]:
    """Validate a submitted spec only; this does not query or modify dashboards."""
    if not ctx.can(Permission.TENANT_READ):
        raise HTTPException(status_code=403, detail="Conductor access denied")
    try:
        enforce_conductor_permission(ctx, ConductorAction.VIEW_CONDUCTOR)
        return validate_chart_spec(payload.spec)
    except AppError as exc:
        _handle_error(exc)
