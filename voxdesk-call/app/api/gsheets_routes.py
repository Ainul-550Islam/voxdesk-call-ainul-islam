# File: app/api/gsheets_routes.py — F11: append leads, and see whether it works
"""The two operator endpoints behind the Google Sheets integration.

* ``GET  /api/integrations/gsheets/status`` — is it connected, where does it point,
  has the last write succeeded (``integration:read``)
* ``POST /api/integrations/gsheets/append`` — append these leads now
  (``integration:sync``)

Why appending is ``integration:sync`` and not ``integration:write``: changing the
*configuration* is a write, and this endpoint does not change it. Firing a sync is
the operation that spends the tenant's Google quota and puts rows into a document
a human is reading — the codebase already separates those two (`INTEGRATION_SYNC`
exists for exactly this reason in the CRM path), and a wrong lead in a shared
sheet is visible to whoever is looking at it.

The batch is bounded at 50 leads. Each lead gets its own result row, and one failure
does not abort the rest: a lead the sheet already contains is a *skip*, not an
error, and an operator retrying a batch should not have to guess which of the 50
landed.

Nothing here sends anything to a provider the caller did not ask for: a lead is
looked up **scoped to this tenant**, so a guessed id from another tenant is a 404
entry rather than an append.
"""

from __future__ import annotations

import uuid
from typing import Any

from fastapi import APIRouter, Depends
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth.dependencies import Permission, TenantContext, require_permission
from app.db.models import Lead
from app.db.session import get_session
from app.integrations.gsheets import SheetError
from app.services import gsheets_export_service as sheets

router = APIRouter(tags=["integrations-gsheets"])

#: One request appends at most this many leads.
MAX_LEADS_PER_REQUEST = 50


class AppendRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    lead_ids: list[uuid.UUID] = Field(..., min_length=1, max_length=MAX_LEADS_PER_REQUEST)


def _error(status: int, code: str, message: str) -> JSONResponse:
    body = {"code": code, "message": message}
    return JSONResponse(status_code=status, content={"detail": body, "error": body})


@router.get("/api/integrations/gsheets/status")
async def gsheets_status(
    ctx: TenantContext = Depends(require_permission(Permission.INTEGRATION_READ)),
    session: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    """The settings view: connected, where it points, and whether the last write worked."""
    return await sheets.status(session, ctx.tenant.id)


@router.post("/api/integrations/gsheets/append")
async def gsheets_append(
    payload: AppendRequest,
    ctx: TenantContext = Depends(require_permission(Permission.INTEGRATION_SYNC)),
    session: AsyncSession = Depends(get_session),
) -> Any:
    """Append the given leads to the tenant's sheet, one row each."""
    rows = (
        await session.execute(
            select(Lead).where(
                Lead.tenant_id == ctx.tenant.id, Lead.id.in_(list(payload.lead_ids))
            )
        )
    ).scalars().all()
    by_id = {str(lead.id): lead for lead in rows}

    results: list[dict[str, Any]] = []
    appended = skipped = failed = 0
    for lead_id in payload.lead_ids:
        key = str(lead_id)
        lead = by_id.get(key)
        if lead is None:
            # Either it does not exist or it belongs to another tenant. Both are the
            # same answer on purpose: a 403-shaped "exists but not yours" leaks ids.
            results.append({"lead_id": key, "status": "error", "code": "LEAD_NOT_FOUND"})
            failed += 1
            continue
        try:
            outcome = await sheets.append_lead(
                session, tenant_id=ctx.tenant.id, lead=lead
            )
        except SheetError as exc:
            await session.rollback()
            if exc.status_code in (409, 404) and exc.code == sheets.GSHEETS_NOT_CONNECTED:
                return _error(409, exc.code, exc.message)
            results.append(
                {
                    "lead_id": key,
                    "status": "error",
                    "code": exc.code,
                    "message": exc.message,
                    "retryable": exc.retryable,
                }
            )
            failed += 1
            continue
        results.append(outcome)
        if outcome["status"] == "skipped_duplicate":
            skipped += 1
        else:
            appended += 1

    await session.commit()
    return {
        "results": results,
        "requested": len(payload.lead_ids),
        "appended": appended,
        "skipped": skipped,
        "failed": failed,
    }
