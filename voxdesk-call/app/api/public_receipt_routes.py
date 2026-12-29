# File: app/api/public_receipt_routes.py — the caller's side of a receipt (P3)
"""Public receipt endpoints: a signed link, and nothing else.

There is no session, no API key and no login here -- the token *is* the
credential. Three rules keep that acceptable:

* **The token is the only key.** Every lookup goes through
  ``receipts.resolve_token``, which hashes the token, rejects unknown, expired and
  revoked links identically, and returns one row. A caller cannot enumerate.
* **Minimal PII.** The response is the payload built at publish time: what we said,
  what we promised, when it is due. No transcript, no recording, no internal ids
  beyond the receipt's own. A correction carries a free-text reporter name and
  nothing else.
* **Rate limited per address and per token**, so a leaked link cannot be brute
  forced or used to hammer the database, and a 429 never says which limit tripped.

Corrections are the point of the page: a caller who disagrees becomes a row that
an operator resolves, and an accepted correction becomes a regression test. The
public side can only *open* a dispute; it can never mark one resolved.
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.rate_limit import allow_identity_action, client_ip
from app.db.models import AuditAction
from app.db.session import get_session
from app.trust import receipts as receipt_service

router = APIRouter(tags=["public-receipt"])

#: A human opens a link a handful of times; a script opens it thousands.
TOKEN_BUDGET = 30
TOKEN_WINDOW_SECONDS = 300.0
IP_BUDGET = 60


async def _enforce(request: Request, token: str) -> None:
    ip = client_ip(request)
    allowed_ip = await allow_identity_action(
        action="public_receipt_ip", who=ip, limit=IP_BUDGET, window=TOKEN_WINDOW_SECONDS
    )
    # The token is hashed inside allow_identity_action; only its digest is used
    # as a rate key, never the token itself in a log line.
    allowed_token = await allow_identity_action(
        action="public_receipt_token",
        who=token,
        limit=TOKEN_BUDGET,
        window=TOKEN_WINDOW_SECONDS,
    )
    if not (allowed_ip and allowed_token):
        raise HTTPException(status_code=429, detail="too many requests")


def _public_view(row) -> dict[str, Any]:
    """Only what the caller may see. Ids are the receipt's own."""
    payload = dict(row.payload or {})
    return {
        "receipt_id": str(row.id),
        "status": row.status,
        "published_at": row.published_at.isoformat() if row.published_at else None,
        "expires_at": row.token_expires_at.isoformat() if row.token_expires_at else None,
        "subject": payload.get("subject", "Your call with us"),
        "call": payload.get("call", {}),
        "summary": payload.get("summary", ""),
        "promises": payload.get("promises", []),
        "withheld_claims": payload.get("withheld_claims", []),
        "note": payload.get("note", ""),
        "caller_confirmed_at": payload.get("caller_confirmed_at"),
        "corrections_open": int(payload.get("corrections_open") or 0),
    }


@router.get("/r/{token}")
async def read_receipt(
    token: str,
    request: Request,
    session: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    """The receipt this link opens. 404 for unknown, expired and revoked alike."""
    await _enforce(request, token)
    row = await receipt_service.resolve_token(session, token)
    if row is None:
        raise HTTPException(status_code=404, detail="receipt not found or no longer available")
    return _public_view(row)


class CorrectionBody(BaseModel):
    field: str = Field(max_length=40)
    corrected_value: str = Field(min_length=1, max_length=4000)
    previous_value: str = Field(default="", max_length=4000)
    reason: str = Field(default="", max_length=2000)
    #: Free text the caller chooses to give ("the person I spoke to"). No email,
    #: no phone number: this endpoint must not become a PII collector.
    reporter: str = Field(default="", max_length=120)


@router.post("/r/{token}/corrections")
async def create_correction(
    token: str,
    body: CorrectionBody,
    request: Request,
    session: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    """Open a dispute about one field. A person resolves it, never this endpoint."""
    await _enforce(request, token)
    row = await receipt_service.resolve_token(session, token)
    if row is None:
        raise HTTPException(status_code=404, detail="receipt not found or no longer available")

    try:
        correction = await receipt_service.add_correction(
            session,
            tenant_id=row.tenant_id,
            receipt_id=row.id,
            field_name=body.field,
            corrected_value=body.corrected_value,
            previous_value=body.previous_value,
            reason=body.reason,
            reporter=body.reporter,
        )
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc

    await session.commit()
    return {
        "correction_id": str(correction.id),
        "status": correction.status,
        "message": "Thank you. A person will review this and reply.",
    }


@router.post("/r/{token}/confirm")
async def confirm_receipt(
    token: str,
    request: Request,
    session: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    """The caller says the receipt is right. Recorded, and audit-logged.

    Confirmation is *not* used to un-block anything: a receipt the Truth Gate
    blocked stays blocked, because a caller agreeing with a wrong price does not
    make it right.
    """
    from app.auth.service import record_audit
    from app.trust.promises import utcnow

    await _enforce(request, token)
    row = await receipt_service.resolve_token(session, token)
    if row is None:
        raise HTTPException(status_code=404, detail="receipt not found or no longer available")

    payload = dict(row.payload or {})
    already = payload.get("caller_confirmed_at")
    if not already:
        confirmed_at = utcnow().isoformat()
        payload["caller_confirmed_at"] = confirmed_at
        row.payload = payload
        await record_audit(
            session,
            action=AuditAction.RECEIPT_CONFIRMED,
            tenant_id=row.tenant_id,
            actor_type="human",
            resource_type="call_receipt",
            resource_id=row.id,
            detail={"confirmed_at": confirmed_at, "ip_present": bool(client_ip(request))},
            commit=False,
        )
        await session.commit()

    return {
        "receipt_id": str(row.id),
        "caller_confirmed_at": payload.get("caller_confirmed_at"),
        "already_confirmed": bool(already),
    }


__all__ = ["router"]
