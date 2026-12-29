# File: app/trust/jobs.py — durable handlers for the trust layer
"""Three durable jobs, registered on the existing worker.

``PROMISE_EXTRACT``      one call's transcript -> ``call_promises`` rows.
``PROMISE_BREACH_SCAN``  one tenant's overdue promises -> ``breached`` + the
                         tenant's alert rules (metric ``promise_breaches``).
``RECEIPT_SEND``         build + gate + publish one call's receipt, then text the
                         signed link.

Each handler installs the tenant context itself: the worker process has no
request, and the trust tables are under RLS like every other tenant table.
Payloads carry ids only -- never a phone number, never a token.
"""

from __future__ import annotations

import os
import uuid

from sqlalchemy import select

from app.db.models import Call
from app.db.rls import set_tenant_context
from app.db.session import get_sessionmaker
from app.jobs.models import PermanentJobError, RetryableJobError
from app.jobs.types import ExecutionResult, JobType, register_handler
from app.trust import promises, receipts


def _uuid_payload(payload: dict, key: str, *, job: str) -> uuid.UUID:
    raw = payload.get(key)
    if not isinstance(raw, str):
        raise PermanentJobError(f"{job}_payload", f"the job payload has no {key}")
    try:
        return uuid.UUID(raw)
    except ValueError as exc:
        raise PermanentJobError(f"{job}_payload", f"the job payload {key} is not a UUID") from exc


def public_receipt_base_url() -> str:
    """Where the receipt link points. Configuration, never a guess."""
    base = (os.getenv("PUBLIC_RECEIPT_BASE_URL") or "").strip()
    if not base:
        raise PermanentJobError(
            "receipt_base_url_missing",
            "PUBLIC_RECEIPT_BASE_URL is not set, so a receipt link cannot be built",
        )
    return base.rstrip("/")


@register_handler(JobType.PROMISE_EXTRACT)
async def handle_promise_extract(job) -> ExecutionResult:
    """Extract promises for one call, idempotently."""
    call_id = _uuid_payload(job.payload or {}, "call_id", job="promise_extract")

    async with get_sessionmaker()() as session:
        await set_tenant_context(session, job.tenant_id)
        call = (
            await session.scalars(
                select(Call).where(Call.id == call_id, Call.tenant_id == job.tenant_id)
            )
        ).first()
        if call is None:
            raise PermanentJobError(
                "promise_extract_call_missing", "the call does not exist in this job's tenant"
            )
        rows = await promises.extract_for_call(
            session, tenant_id=job.tenant_id, call_id=call_id
        )
        await session.commit()

    return ExecutionResult.ok(f"extracted {len(rows)} promises for call {call_id}")


@register_handler(JobType.PROMISE_BREACH_SCAN)
async def handle_promise_breach_scan(job) -> ExecutionResult:
    """Mark overdue promises breached and let the tenant's alert rules fire."""
    tenant_id = _uuid_payload(
        job.payload or {}, "tenant_id", job="promise_breach_scan"
    ) if (job.payload or {}).get("tenant_id") else job.tenant_id
    if tenant_id != job.tenant_id:
        raise PermanentJobError(
            "promise_breach_scan_tenant", "the payload tenant does not match the job tenant"
        )

    async with get_sessionmaker()() as session:
        await set_tenant_context(session, tenant_id)
        scan = await promises.scan_tenant(session, tenant_id=tenant_id)
        await session.commit()

    return ExecutionResult.ok(
        f"breached {scan.count} promises; "
        f"{scan.overdue_without_deadline} pending without a deadline; "
        f"{len(scan.alert_evaluations)} alert rules evaluated"
    )


@register_handler(JobType.RECEIPT_SEND)
async def handle_receipt_send(job) -> ExecutionResult:
    """Build, gate, publish and text one receipt link."""
    call_id = _uuid_payload(job.payload or {}, "call_id", job="receipt_send")

    async with get_sessionmaker()() as session:
        await set_tenant_context(session, job.tenant_id)
        call = (
            await session.scalars(
                select(Call).where(Call.id == call_id, Call.tenant_id == job.tenant_id)
            )
        ).first()
        if call is None:
            raise PermanentJobError(
                "receipt_send_call_missing", "the call does not exist in this job's tenant"
            )

        receipt = await receipts.upsert_receipt(
            session, tenant_id=job.tenant_id, call_id=call_id
        )
        try:
            published, token = await receipts.publish_receipt(
                session, tenant_id=job.tenant_id, receipt_id=receipt.id
            )
        except PermissionError as exc:
            await session.commit()
            # A blocked receipt is a finding, not a transient failure: retrying
            # would produce the same refusal forever.
            raise PermanentJobError("receipt_blocked_by_truth_gate", str(exc)) from exc

        if not token:
            await session.commit()
            raise PermanentJobError(
                "receipt_token_missing", "publish produced no token; nothing was sent"
            )

        base = public_receipt_base_url()
        link = f"{base}/r/{token}"
        target = (call.from_number or "").strip()
        if not target:
            await session.commit()
            raise PermanentJobError(
                "receipt_send_no_recipient", "the call has no caller number to text"
            )

        from app.integrations.notifications import send_sms
        from app.trust.payments import assert_no_pin_request

        body = (
            "VoxDesk: here is the receipt of our call, including what we promised: "
            f"{link} (valid 7 days)."
        )
        assert_no_pin_request(body)
        sent = await send_sms(target, body)
        await session.commit()

    if not sent:
        raise RetryableJobError(
            "receipt_sms_failed", "the SMS provider did not accept the receipt message"
        )
    return ExecutionResult.ok(f"receipt {published.id} published and sent")


__all__ = [
    "handle_promise_breach_scan",
    "handle_promise_extract",
    "handle_receipt_send",
    "public_receipt_base_url",
]
