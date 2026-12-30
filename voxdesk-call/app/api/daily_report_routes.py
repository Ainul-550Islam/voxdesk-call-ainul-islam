# File: app/api/daily_report_routes.py — F10: read yesterday, or recompute it
"""The operator side of the daily report.

* ``GET  /api/daily-reports``                    — this tenant's reports, newest first
* ``GET  /api/daily-reports/{report_date}``      — one day, or 404
* ``POST /api/daily-reports/{report_date}/run``  — compute it now

Reading is ``analytics:read``. *Recomputing* is ``tenant:update``, because a
re-run rewrites the record of a day somebody has already been sent: that is a
state change on the tenant's operational history, not a read.

Two refusals worth naming:

* A **future** date is a 400. A report about a day that has not finished is a
  different product ("so far today"), and letting the endpoint produce one would
  make the same URL mean two things depending on the clock.
* A second ``run`` for the same date does **not** silently recompute. It returns
  the stored row with ``created: false`` and ``regenerated: false``, because the
  figures a business was sent must not change under it. Overwriting is an explicit
  ``?regenerate=true`` — which bumps ``generation_count`` and says so in the row.

Nothing here reaches a provider, and no endpoint in this module sends anything:
delivery is the outbox's job, and the row reports its own ``delivery_state``.
"""

from __future__ import annotations

from datetime import date, datetime, timezone
from typing import Any

from fastapi import APIRouter, Depends, Query
from fastapi.responses import JSONResponse
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth.dependencies import Permission, TenantContext, require_permission
from app.db.daily_report_models import DailyReport
from app.db.models import Tenant
from app.db.session import get_session
from app.jobs import daily_report as reports

router = APIRouter(tags=["daily-reports"])

MAX_LIMIT = 366


def _error(status: int, code: str, message: str) -> JSONResponse:
    body = {"code": code, "message": message}
    return JSONResponse(status_code=status, content={"detail": body, "error": body})


@router.get("/api/daily-reports")
async def list_daily_reports(
    limit: int = Query(default=30, ge=1, le=MAX_LIMIT),
    offset: int = Query(default=0, ge=0),
    ctx: TenantContext = Depends(require_permission(Permission.ANALYTICS_READ)),
    session: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    """This tenant's stored reports, newest first. There is no on-the-fly row."""
    rows = (
        await session.execute(
            select(DailyReport)
            .where(DailyReport.tenant_id == ctx.tenant.id)
            .order_by(DailyReport.report_date.desc())
            .limit(limit)
            .offset(offset)
        )
    ).scalars().all()
    total = (
        await session.execute(
            select(func.count())
            .select_from(DailyReport)
            .where(DailyReport.tenant_id == ctx.tenant.id)
        )
    ).scalar_one()
    return {
        "items": [row.as_dict() for row in rows],
        "count": len(rows),
        "total": int(total),
        "limit": limit,
        "offset": offset,
    }


@router.get("/api/daily-reports/{report_date}")
async def get_daily_report(
    report_date: date,
    ctx: TenantContext = Depends(require_permission(Permission.ANALYTICS_READ)),
    session: AsyncSession = Depends(get_session),
) -> Any:
    """One day's report, exactly as it was generated."""
    row = (
        await session.execute(
            select(DailyReport).where(
                DailyReport.tenant_id == ctx.tenant.id,
                DailyReport.report_date == report_date,
            )
        )
    ).scalar_one_or_none()
    if row is None:
        return _error(404, "DAILY_REPORT_NOT_FOUND", "No report exists for that date.")
    return row.as_dict()


@router.post("/api/daily-reports/{report_date}/run")
async def run_daily_report(
    report_date: date,
    regenerate: bool = Query(default=False),
    ctx: TenantContext = Depends(require_permission(Permission.TENANT_UPDATE)),
    session: AsyncSession = Depends(get_session),
) -> Any:
    """Compute the report for a closed day now, or recompute it with ``regenerate``."""
    today_utc = datetime.now(timezone.utc).date()
    if report_date >= today_utc:
        return _error(
            400,
            "REPORT_DATE_NOT_CLOSED",
            "A daily report describes a finished day; today and the future are not closed.",
        )

    # Re-read the tenant inside this session: the row the context carries may be
    # from another session, and the report needs `timezone` from the committed row.
    tenant = await session.get(Tenant, ctx.tenant.id)
    if tenant is None:  # pragma: no cover - a token for a deleted tenant
        return _error(404, "TENANT_NOT_FOUND", "This tenant no longer exists.")

    try:
        row, created = await reports.generate(
            session,
            tenant=tenant,
            report_date=report_date,
            source="manual",
            regenerate=bool(regenerate),
        )
        await session.commit()
    except Exception as exc:  # noqa: BLE001 - the caller gets a typed body, not a 500 page
        await session.rollback()
        return _error(
            500,
            "DAILY_REPORT_FAILED",
            f"The report could not be generated: {type(exc).__name__}",
        )
    body = row.as_dict()
    body["created"] = created
    body["regenerated"] = bool(regenerate) and not created
    return body
