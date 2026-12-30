# File: app/integrations/gsheets_jobs.py — F11: the automatic half
"""Append every captured lead to the tenant's sheet, without blocking the capture.

The API endpoint in `app/api/gsheets_routes.py` is the operator's "do it now".
This module is the same operation on the normal path: a lead is created, a durable
job is written **in the same transaction**, and the worker appends the row moments
later.

Why a job and not an inline call
--------------------------------
`app/leads/service.py::create_lead` runs inside the lead-capture request. A phone
call, a form post or an agent tool call must not wait for a Google round trip, and
more importantly must not *fail* because Google is briefly unavailable: the lead is
the tenant's data; the sheet is a copy. A row in ``jobs`` is the promise that the
copy still happens after a crash, a deploy or a rate-limit. If the enqueue itself
fails, the hook swallows it — the lead survives, which is the correct priority.

Exactly once, and where that comes from
---------------------------------------
Three independent guards, none of which is "trust the scheduler":

1. the job's idempotency key is ``gsheets:append:<lead id>``, so a replayed request,
   a second replica or a retried enqueue collapses onto one ``jobs`` row;
2. the handler skips a lead that no longer exists, and
3. the write itself re-reads column A of the sheet and skips a lead id that is
   already there (`app.integrations.gsheets.append_lead`).

Guard 3 is the one that matters after a crash: the job may run twice, the row is
still written once.

What is retried
---------------
``retryable`` on the typed error decides, not the HTTP verb. A 429 or a 5xx asks
the worker to try again with the normal backoff; a 403 (the spreadsheet was shared
with somebody else) or a bad configuration is ``PermanentJobError`` — retrying it
five times only fills the dead-letter queue with the same certain failure.
"""

from __future__ import annotations

import uuid
from typing import Any

from app.db.models import Lead
from app.integrations.gsheets import SheetError
from app.jobs import queue
from app.jobs.models import PermanentJobError
from app.jobs.types import JobType, register_handler
from app.services import gsheets_export_service as service

#: Attempts for a *transient* Google failure. The sheet-level dedupe makes a retry
#: safe, so this can be a genuine retry budget rather than a single shot.
JOB_MAX_ATTEMPTS = 3


def idempotency_key(lead_id: Any) -> str:
    return f"gsheets:append:{lead_id}"


async def enqueue_lead_append(session, lead: Any) -> bool:
    """Queue one append for a freshly created lead, in the caller's transaction.

    Returns whether a job was written (``False`` when the tenant has no Sheets
    connection, or when the lead is already queued). **Never raises**: this is
    called from lead creation, and no sheet-shaped problem may fail a capture.
    """
    try:
        if not await service.has_connection(session, lead.tenant_id):
            return False
        _, created = await queue.enqueue(
            session,
            tenant_id=lead.tenant_id,
            job_type=JobType.SHEETS_APPEND_LEAD,
            idempotency_key=idempotency_key(lead.id),
            payload={"lead_id": str(lead.id)},
            environment_id=getattr(lead, "environment_id", None),
            max_attempts=JOB_MAX_ATTEMPTS,
        )
        return created
    except Exception as exc:  # noqa: BLE001 - see docstring: capture must survive
        from app.core.logging import log

        log.error(
            "gsheets.enqueue_failed",
            lead_id=str(getattr(lead, "id", "")),
            error=type(exc).__name__,
        )
        return False


@register_handler(JobType.SHEETS_APPEND_LEAD)
async def handle_sheets_append(job: Any) -> dict[str, Any]:
    """Append the job's lead to the tenant's sheet."""
    payload = getattr(job, "payload", None) or {}
    raw_lead_id = payload.get("lead_id")
    if not raw_lead_id:
        raise PermanentJobError("sheets append job has no lead_id in its payload")
    try:
        lead_id = uuid.UUID(str(raw_lead_id))
    except ValueError as exc:
        raise PermanentJobError(f"lead_id is not a UUID: {raw_lead_id!r}") from exc

    tenant_id = getattr(job, "tenant_id", None)
    if tenant_id is None:
        raise PermanentJobError("sheets append job has no tenant")

    from app.db.session import get_sessionmaker

    async with get_sessionmaker()() as session:
        lead = await session.get(Lead, lead_id)
        if lead is None or lead.tenant_id != tenant_id:
            # Deleted or never ours. Nothing to append, and no number of attempts
            # will produce the row — the sheet simply never hears about it.
            raise PermanentJobError(f"lead {lead_id} does not exist for this tenant")
        try:
            outcome = await service.append_lead(session, tenant_id=tenant_id, lead=lead)
        except SheetError as exc:
            if exc.status_code == 409 and exc.code == service.GSHEETS_NOT_CONNECTED:
                # The connection was removed between enqueue and execution. Not a
                # failure of this lead; the job is done and says so.
                await session.commit()
                return {"status": "not_connected", "lead_id": str(lead_id)}
            await session.commit()  # keep the health row we just wrote
            if exc.retryable:
                raise
            raise PermanentJobError(f"{exc.code}: {exc.message}") from exc
        await session.commit()
        return outcome


__all__ = [
    "JOB_MAX_ATTEMPTS",
    "enqueue_lead_append",
    "handle_sheets_append",
    "idempotency_key",
]
