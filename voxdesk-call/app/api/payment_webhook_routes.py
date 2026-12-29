# File: app/api/payment_webhook_routes.py — the bKash callback endpoint (P5)
"""Where bKash tells us a caller pressed "Pay".

This endpoint is unauthenticated by necessity, so it trusts nothing:

* ``status=success`` in the query string is **advisory**. Anyone can type it. The
  intent becomes ``paid`` only after ``payments.handle_callback`` asks bKash's own
  API and gets ``Completed`` with a transaction id and a matching amount.
* Unknown ``paymentID`` is a 404-shaped answer with no detail about our rows.
* Repeat callbacks are idempotent: the same transaction never double-books, and
  the second callback returns the same ``paid`` answer without a second audit row.
* Nothing here reads or accepts a PIN, an OTP or a card number. Those are entered
  on bKash's page, which is the only party that may see them.

Rate limited per address so the endpoint cannot be used to make us hammer the
provider.
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.rate_limit import allow_identity_action, client_ip
from app.db.session import get_session
from app.trust import payments

router = APIRouter(prefix="/api/webhooks", tags=["payment-webhook"])

#: Real callbacks are one per payment; 60/minute per address is generous and stops
#: a script from turning our provider credentials into a query amplifier.
CALLBACK_BUDGET = 60
CALLBACK_WINDOW_SECONDS = 60.0


async def _enforce(request: Request) -> None:
    allowed = await allow_identity_action(
        action="bkash_callback",
        who=client_ip(request),
        limit=CALLBACK_BUDGET,
        window=CALLBACK_WINDOW_SECONDS,
    )
    if not allowed:
        raise HTTPException(status_code=429, detail="too many requests")


async def _handle(
    request: Request,
    session: AsyncSession,
    *,
    payment_id: str,
    query_status: str,
) -> dict[str, Any]:
    await _enforce(request)
    if not payment_id:
        raise HTTPException(status_code=400, detail="missing paymentID")

    try:
        outcome = await payments.handle_callback(session, payment_id=payment_id)
    except payments.PaymentNotConfigured as exc:
        # Configuration, not the caller's fault -- and never a fake "paid".
        await session.rollback()
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    except payments.PaymentProviderError as exc:
        await session.rollback()
        raise HTTPException(status_code=502, detail=f"provider verification failed: {exc}") from exc

    await session.commit()
    if outcome.status == "unknown_payment":
        raise HTTPException(status_code=404, detail="unknown payment")

    return {
        "status": outcome.status,
        "verified": outcome.accepted,
        "already_paid": outcome.already_paid,
        # Echoed for the operator's logs; it is not what decided anything.
        "callback_status": query_status,
        "reason": outcome.reason,
    }


@router.get("/bkash")
async def bkash_callback_get(
    request: Request,
    paymentID: str = Query(default="", max_length=64),
    status: str = Query(default="", max_length=32),
    session: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    """bKash's browser redirect lands here (GET with query string)."""
    return await _handle(request, session, payment_id=paymentID, query_status=status)


@router.post("/bkash")
async def bkash_callback_post(
    request: Request,
    paymentID: str = Query(default="", max_length=64),
    status: str = Query(default="", max_length=32),
    session: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    """Server-to-server notification, when the merchant account sends one."""
    body: dict[str, Any] = {}
    try:
        body = await request.json()
    except Exception:
        body = {}
    if not paymentID:
        paymentID = str(body.get("paymentID") or "")
    return await _handle(request, session, payment_id=paymentID, query_status=status)


__all__ = ["router"]
