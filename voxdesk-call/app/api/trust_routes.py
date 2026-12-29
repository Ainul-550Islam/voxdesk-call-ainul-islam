# File: app/api/trust_routes.py — Promise Ledger, receipts, disputes, claim checks
"""Authenticated trust API (P2, P3, P4).

Every route is tenant-scoped by the token: the tenant in the credential is the
only tenant, and an id from elsewhere is a 404, never a 403 -- a 403 confirms the
row exists. Reads need ``call:read``; anything that changes what a caller will see
needs ``call:write``, so an analyst with read access cannot publish a receipt.

The public, token-only endpoints live in ``app/api/public_receipt_routes.py``;
this module is the operator's side of the same rows.
"""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth.dependencies import TenantContext, require_permission
from app.auth.permissions import Permission
from app.db.models import Call
from app.db.trust_models import (
    CallPromise,
    CallReceipt,
    ClaimCheck,
    PaymentIntent,
    ReceiptCorrection,
)
from app.db.session import get_session
from app.trust import promises as promise_service
from app.trust import receipts as receipt_service
from app.trust import truth_gate

router = APIRouter(prefix="/api/trust", tags=["trust"])


def _iso(value: datetime | None) -> str | None:
    return value.isoformat() if value else None


# --------------------------------------------------------------------------- #
# Promise Ledger
# --------------------------------------------------------------------------- #

class PromiseOut(BaseModel):
    id: str
    call_id: str
    promise_text: str
    quote: str
    category: str
    status: str
    language: str
    due_at: str | None
    confidence: float
    breached_at: str | None
    resolution_note: str = ""

    @classmethod
    def of(cls, row: CallPromise) -> "PromiseOut":
        return cls(
            id=str(row.id),
            call_id=str(row.call_id),
            promise_text=row.promise_text,
            quote=row.quote,
            category=row.category,
            status=row.status,
            language=row.language,
            due_at=_iso(row.due_at),
            confidence=row.confidence,
            breached_at=_iso(row.breached_at),
            resolution_note=row.resolution_note,
        )


class PromiseStatusBody(BaseModel):
    status: Literal["pending", "kept", "breached", "disputed", "cancelled"]
    note: str = Field(default="", max_length=2000)


@router.get("/promises", response_model=list[PromiseOut])
async def list_promises(
    ctx: TenantContext = Depends(require_permission(Permission.CALL_READ)),
    session: AsyncSession = Depends(get_session),
    status: str | None = Query(default=None),
    call_id: uuid.UUID | None = Query(default=None),
    limit: int = Query(default=100, ge=1, le=500),
) -> list[PromiseOut]:
    """The tenant's promise ledger, newest first."""
    query = select(CallPromise).where(CallPromise.tenant_id == ctx.tenant_id)
    if status:
        if status not in ("pending", "kept", "breached", "disputed", "cancelled"):
            raise HTTPException(status_code=422, detail=f"unknown status {status!r}")
        query = query.where(CallPromise.status == status)
    if call_id is not None:
        query = query.where(CallPromise.call_id == call_id)
    rows = (
        await session.scalars(query.order_by(CallPromise.detected_at.desc()).limit(limit))
    ).all()
    return [PromiseOut.of(row) for row in rows]


@router.patch("/promises/{promise_id}", response_model=PromiseOut)
async def update_promise(
    promise_id: uuid.UUID,
    body: PromiseStatusBody,
    ctx: TenantContext = Depends(require_permission(Permission.CALL_WRITE)),
    session: AsyncSession = Depends(get_session),
) -> PromiseOut:
    """Mark a promise kept, disputed or cancelled. Writes the audit row with it."""
    try:
        row = await promise_service.set_status(
            session,
            tenant_id=ctx.tenant_id,
            promise_id=promise_id,
            status=body.status,
            note=body.note,
            actor=str(ctx.user_id),
        )
    except LookupError as exc:
        raise HTTPException(status_code=404, detail="promise not found") from exc
    await session.commit()
    return PromiseOut.of(row)


@router.post("/calls/{call_id}/promises/extract")
async def extract_promises(
    call_id: uuid.UUID,
    ctx: TenantContext = Depends(require_permission(Permission.CALL_WRITE)),
    session: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    """Run extraction now instead of waiting for the post-call job."""
    call = (
        await session.scalars(
            select(Call).where(Call.id == call_id, Call.tenant_id == ctx.tenant_id)
        )
    ).first()
    if call is None:
        raise HTTPException(status_code=404, detail="call not found")
    rows = await promise_service.extract_for_call(
        session, tenant_id=ctx.tenant_id, call_id=call_id
    )
    await session.commit()
    return {"call_id": str(call_id), "extracted": len(rows), "promises": [PromiseOut.of(r).model_dump() for r in rows]}


@router.post("/promises/breach-scan")
async def run_breach_scan(
    ctx: TenantContext = Depends(require_permission(Permission.CALL_WRITE)),
    session: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    """Scan this tenant now. The scheduled version is PROMISE_BREACH_SCAN."""
    scan = await promise_service.scan_tenant(session, tenant_id=ctx.tenant_id)
    await session.commit()
    return {
        "breached": scan.count,
        "overdue_without_deadline": scan.overdue_without_deadline,
        "alert_evaluations": len(scan.alert_evaluations),
    }


# --------------------------------------------------------------------------- #
# Receipts
# --------------------------------------------------------------------------- #

class ReceiptOut(BaseModel):
    id: str
    call_id: str
    status: str
    truth_gate_status: str
    gate_blockers: list[Any]
    published_at: str | None
    token_expires_at: str | None
    revoked_at: str | None
    override_by: str | None
    override_reason: str
    payload: dict[str, Any]

    @classmethod
    def of(cls, row: CallReceipt) -> "ReceiptOut":
        return cls(
            id=str(row.id),
            call_id=str(row.call_id),
            status=row.status,
            truth_gate_status=row.truth_gate_status,
            gate_blockers=list(row.gate_blockers or []),
            published_at=_iso(row.published_at),
            token_expires_at=_iso(row.token_expires_at),
            revoked_at=_iso(row.revoked_at),
            override_by=row.override_by,
            override_reason=row.override_reason,
            payload=dict(row.payload or {}),
        )


class PublishBody(BaseModel):
    #: An override is a named human accepting a blocked receipt. Both fields are
    #: required together; the audit row records who and why.
    override_by: str | None = Field(default=None, max_length=120)
    override_reason: str = Field(default="", max_length=2000)


@router.get("/receipts", response_model=list[ReceiptOut])
async def list_receipts(
    ctx: TenantContext = Depends(require_permission(Permission.CALL_READ)),
    session: AsyncSession = Depends(get_session),
    call_id: uuid.UUID | None = Query(default=None),
    limit: int = Query(default=50, ge=1, le=200),
) -> list[ReceiptOut]:
    query = select(CallReceipt).where(CallReceipt.tenant_id == ctx.tenant_id)
    if call_id is not None:
        query = query.where(CallReceipt.call_id == call_id)
    rows = (
        await session.scalars(query.order_by(CallReceipt.created_at.desc()).limit(limit))
    ).all()
    return [ReceiptOut.of(row) for row in rows]


@router.post("/calls/{call_id}/receipt")
async def draft_receipt(
    call_id: uuid.UUID,
    ctx: TenantContext = Depends(require_permission(Permission.CALL_WRITE)),
    session: AsyncSession = Depends(get_session),
) -> ReceiptOut:
    """Build or refresh the draft receipt for one call."""
    call = (
        await session.scalars(
            select(Call).where(Call.id == call_id, Call.tenant_id == ctx.tenant_id)
        )
    ).first()
    if call is None:
        raise HTTPException(status_code=404, detail="call not found")
    row = await receipt_service.upsert_receipt(
        session, tenant_id=ctx.tenant_id, call_id=call_id
    )
    await session.commit()
    return ReceiptOut.of(row)


@router.post("/receipts/{receipt_id}/publish")
async def publish_receipt(
    receipt_id: uuid.UUID,
    body: PublishBody,
    ctx: TenantContext = Depends(require_permission(Permission.CALL_WRITE)),
    session: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    """Publish and return the public link **once**.

    The token is not stored, so this response is the only copy. A blocked receipt
    needs ``override_by`` and ``override_reason``; without them nothing is
    published and the caller is told why.
    """
    try:
        row, token = await receipt_service.publish_receipt(
            session,
            tenant_id=ctx.tenant_id,
            receipt_id=receipt_id,
            override_by=body.override_by,
            override_reason=body.override_reason,
        )
    except LookupError as exc:
        raise HTTPException(status_code=404, detail="receipt not found") from exc
    except PermissionError as exc:
        await session.commit()
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    await session.commit()

    from app.trust.jobs import public_receipt_base_url

    try:
        base = public_receipt_base_url()
        link = f"{base}/r/{token}"
    except Exception:
        # The receipt is published; without a configured base URL the operator
        # gets the path and a clear message rather than a broken absolute link.
        link = f"/r/{token}"
    return {
        "receipt": ReceiptOut.of(row).model_dump(),
        "public_link": link,
        "token_shown_once": True,
    }


@router.post("/receipts/{receipt_id}/revoke", response_model=ReceiptOut)
async def revoke_receipt(
    receipt_id: uuid.UUID,
    ctx: TenantContext = Depends(require_permission(Permission.CALL_WRITE)),
    session: AsyncSession = Depends(get_session),
) -> ReceiptOut:
    try:
        row = await receipt_service.revoke_receipt(
            session, tenant_id=ctx.tenant_id, receipt_id=receipt_id, actor=str(ctx.user_id)
        )
    except LookupError as exc:
        raise HTTPException(status_code=404, detail="receipt not found") from exc
    await session.commit()
    return ReceiptOut.of(row)


# --------------------------------------------------------------------------- #
# Disputes / corrections
# --------------------------------------------------------------------------- #

class CorrectionOut(BaseModel):
    id: str
    receipt_id: str
    field: str
    previous_value: str
    corrected_value: str
    reason: str
    status: str
    reporter: str
    regression_test: str | None
    created_at: str | None
    resolved_at: str | None

    @classmethod
    def of(cls, row: ReceiptCorrection) -> "CorrectionOut":
        return cls(
            id=str(row.id),
            receipt_id=str(row.receipt_id),
            field=row.field,
            previous_value=row.previous_value,
            corrected_value=row.corrected_value,
            reason=row.reason,
            status=row.status,
            reporter=row.reporter,
            regression_test=row.regression_test,
            created_at=_iso(row.created_at),
            resolved_at=_iso(row.resolved_at),
        )


class ResolveBody(BaseModel):
    decision: Literal["accepted", "rejected", "disputed"]
    note: str = Field(default="", max_length=2000)


@router.get("/disputes", response_model=list[CorrectionOut])
async def list_disputes(
    ctx: TenantContext = Depends(require_permission(Permission.CALL_READ)),
    session: AsyncSession = Depends(get_session),
    status: str | None = Query(default=None),
    limit: int = Query(default=100, ge=1, le=500),
) -> list[CorrectionOut]:
    query = select(ReceiptCorrection).where(ReceiptCorrection.tenant_id == ctx.tenant_id)
    if status:
        if status not in ("open", "accepted", "rejected", "disputed"):
            raise HTTPException(status_code=422, detail=f"unknown status {status!r}")
        query = query.where(ReceiptCorrection.status == status)
    rows = (
        await session.scalars(
            query.order_by(ReceiptCorrection.created_at.desc()).limit(limit)
        )
    ).all()
    return [CorrectionOut.of(row) for row in rows]


@router.post("/disputes/{correction_id}/resolve")
async def resolve_dispute(
    correction_id: uuid.UUID,
    body: ResolveBody,
    ctx: TenantContext = Depends(require_permission(Permission.CALL_WRITE)),
    session: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    """Accept, reject or dispute a caller's correction.

    Accepting mints a regression case: the response carries the test id and the
    corpus entry that ``tests/trust/test_corrections_regression.py`` will replay.
    """
    try:
        result = await receipt_service.resolve_correction(
            session,
            tenant_id=ctx.tenant_id,
            correction_id=correction_id,
            decision=body.decision,
            actor=str(ctx.user_id),
            note=body.note,
        )
    except LookupError as exc:
        raise HTTPException(status_code=404, detail="correction not found") from exc
    await session.commit()
    return {
        "correction": CorrectionOut.of(result.correction).model_dump(),
        "regression_test": result.regression_test,
        "corpus_entry": result.corpus_entry,
    }


# --------------------------------------------------------------------------- #
# Truth Guard
# --------------------------------------------------------------------------- #

class ClaimFactsBody(BaseModel):
    allowed_prices: list[str] = Field(default_factory=list)
    allowed_dates: list[str] = Field(default_factory=list)
    booking_confirmed: bool = False
    sources: list[str] = Field(default_factory=list)

    def to_facts(self) -> truth_gate.ClaimFacts:
        return truth_gate.ClaimFacts(
            allowed_prices=frozenset(self.allowed_prices),
            allowed_dates=frozenset(self.allowed_dates),
            booking_confirmed=self.booking_confirmed,
            sources=tuple(self.sources),
        )


class ClaimCheckBody(BaseModel):
    sentence: str = Field(min_length=1, max_length=4000)
    facts: ClaimFactsBody = Field(default_factory=ClaimFactsBody)


class ClaimCheckOut(BaseModel):
    id: str
    call_id: str | None
    mode: str
    sentence: str
    verdict: str
    reasons: list[Any]
    latency_ms: float
    blocked: bool
    created_at: str | None

    @classmethod
    def of(cls, row: ClaimCheck) -> "ClaimCheckOut":
        return cls(
            id=str(row.id),
            call_id=str(row.call_id) if row.call_id else None,
            mode=row.mode,
            sentence=row.sentence,
            verdict=row.verdict,
            reasons=list(row.reasons or []),
            latency_ms=row.latency_ms,
            blocked=row.blocked,
            created_at=_iso(row.created_at),
        )


@router.post("/claim-checks/preview")
async def preview_claim_check(
    body: ClaimCheckBody,
    ctx: TenantContext = Depends(require_permission(Permission.CALL_READ)),
) -> dict[str, Any]:
    """Dry run for the builder UI: same code path, nothing persisted, nothing spoken."""
    decision = await truth_gate.guard_sentence(
        None, tenant_id=ctx.tenant_id, sentence=body.sentence, facts=body.facts.to_facts()
    )
    return {
        "allowed": decision.allowed,
        "spoken": decision.spoken,
        "reasons": decision.verdict.reasons,
        "kinds": decision.verdict.kinds,
        "latency_ms": decision.verdict.latency_ms,
        "budget_ms": truth_gate.sentence_latency_budget_ms(),
    }


@router.get("/claim-checks", response_model=list[ClaimCheckOut])
async def list_claim_checks(
    ctx: TenantContext = Depends(require_permission(Permission.CALL_READ)),
    session: AsyncSession = Depends(get_session),
    call_id: uuid.UUID | None = Query(default=None),
    mode: str | None = Query(default=None, pattern="^(realtime|posthoc)$"),
    limit: int = Query(default=100, ge=1, le=500),
) -> list[ClaimCheckOut]:
    query = select(ClaimCheck).where(ClaimCheck.tenant_id == ctx.tenant_id)
    if call_id is not None:
        query = query.where(ClaimCheck.call_id == call_id)
    if mode is not None:
        query = query.where(ClaimCheck.mode == mode)
    rows = (
        await session.scalars(query.order_by(ClaimCheck.created_at.desc()).limit(limit))
    ).all()
    return [ClaimCheckOut.of(row) for row in rows]


class PublishCheckBody(BaseModel):
    config: dict[str, Any]
    has_price_source: bool = False
    has_calendar_integration: bool = False
    has_booking_integration: bool = False


@router.post("/publish-check")
async def publish_check(
    body: PublishCheckBody,
    ctx: TenantContext = Depends(require_permission(Permission.CALL_READ)),
) -> dict[str, Any]:
    """What the publish gate would say about this config, without publishing it."""
    verdict = truth_gate.check_publish(
        body.config,
        has_price_source=body.has_price_source,
        has_calendar_integration=body.has_calendar_integration,
        has_booking_integration=body.has_booking_integration,
    )
    return verdict.as_dict()


# --------------------------------------------------------------------------- #
# Payments (operator view)
# --------------------------------------------------------------------------- #

class PaymentIntentOut(BaseModel):
    id: str
    call_id: str | None
    promise_id: str | None
    provider: str
    amount_bdt: str
    currency: str
    status: str
    invoice_number: str
    provider_payment_id: str | None
    provider_trx_id: str | None
    checkout_url: str
    expires_at: str | None
    paid_at: str | None
    last_verified_at: str | None

    @classmethod
    def of(cls, row: PaymentIntent) -> "PaymentIntentOut":
        return cls(
            id=str(row.id),
            call_id=str(row.call_id) if row.call_id else None,
            promise_id=str(row.promise_id) if row.promise_id else None,
            provider=row.provider,
            amount_bdt=f"{float(row.amount_bdt):.2f}",
            currency=row.currency,
            status=row.status,
            invoice_number=row.invoice_number,
            provider_payment_id=row.provider_payment_id,
            provider_trx_id=row.provider_trx_id,
            checkout_url=row.checkout_url,
            expires_at=_iso(row.expires_at),
            paid_at=_iso(row.paid_at),
            last_verified_at=_iso(row.last_verified_at),
        )


@router.get("/payments", response_model=list[PaymentIntentOut])
async def list_payments(
    ctx: TenantContext = Depends(require_permission(Permission.CALL_READ)),
    session: AsyncSession = Depends(get_session),
    limit: int = Query(default=50, ge=1, le=200),
) -> list[PaymentIntentOut]:
    rows = (
        await session.scalars(
            select(PaymentIntent)
            .where(PaymentIntent.tenant_id == ctx.tenant_id)
            .order_by(PaymentIntent.created_at.desc())
            .limit(limit)
        )
    ).all()
    return [PaymentIntentOut.of(row) for row in rows]


__all__ = ["router"]
