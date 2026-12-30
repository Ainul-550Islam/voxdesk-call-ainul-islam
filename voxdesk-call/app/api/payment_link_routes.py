# File: app/api/payment_link_routes.py — F12: the tenant's price list, and what was sent
"""The operator side of the payment-link tool.

* ``GET    /api/billing/payment-options``             — this tenant's catalogue
* ``POST   /api/billing/payment-options``             — add one
* ``PATCH  /api/billing/payment-options/{key}``       — re-price or retire it
* ``GET    /api/billing/payment-links``               — every link the agent created

Reading is ``billing:read``; writing the catalogue is ``billing:write``, because the
number written here is the number a voice agent will read out loud to a caller.

Three rules, each of which is a way a caller gets charged the wrong amount:

* **No free-form amount on the read path.** The voice tool never receives an amount;
  it names a key. This module is the only place an amount is set, and it is set by a
  human with ``billing:write``.
* **Keys are immutable.** Renaming a key after links were sent would make the ledger
  ambiguous ("which price was `deposit`?"), and would silently re-point a cached tool
  schema at a different price. A changed price is a changed ``amount_minor``; a
  changed key is a new option and a retired old one.
* **A currency is 3 letters and the amount is in minor units.** No float crosses this
  boundary in either direction, so nothing can round a customer's money.

Nothing here calls a payment provider, and nothing here marks a link paid: creating a
link is not collecting money, and only a verified provider event may claim that.
"""

from __future__ import annotations

import re
from datetime import datetime, timezone
from typing import Any

from fastapi import APIRouter, Depends, Query
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field, field_validator
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent.tools.payment_link import format_amount
from app.auth.dependencies import Permission, TenantContext, require_permission
from app.db.payment_link_models import MAX_AMOUNT_MINOR, PaymentLink, PaymentOption
from app.db.session import get_session

router = APIRouter(tags=["billing-payments"])

MAX_LIMIT = 200
_KEY = re.compile(r"^[a-z0-9][a-z0-9_]{1,47}$")
_CURRENCY = re.compile(r"^[A-Z]{3}$")


def _error(status: int, code: str, message: str) -> JSONResponse:
    body = {"code": code, "message": message}
    return JSONResponse(status_code=status, content={"detail": body, "error": body})


def _option_view(row: PaymentOption) -> dict[str, Any]:
    return {
        "key": row.key,
        "label": row.label,
        "description": row.description,
        "amount_minor": int(row.amount_minor),
        "amount_text": format_amount(int(row.amount_minor), row.currency),
        "currency": row.currency,
        "active": bool(row.active),
        "created_at": row.created_at.isoformat() if row.created_at else None,
        "updated_at": row.updated_at.isoformat() if row.updated_at else None,
    }


def _link_view(row: PaymentLink) -> dict[str, Any]:
    return {
        "id": str(row.id),
        "call_id": str(row.call_id) if row.call_id else None,
        "option": row.option_key,
        "label": row.label,
        "amount_minor": int(row.amount_minor),
        "amount_text": format_amount(int(row.amount_minor), row.currency),
        "currency": row.currency,
        "provider": row.provider,
        "external_id": row.external_id,
        # The URL is included here and nowhere else: an operator with billing:read
        # is the one person who may need to re-send it.
        "url": row.url,
        "status": row.status,
        "created_at": row.created_at.isoformat() if row.created_at else None,
        "sent_at": row.sent_at.isoformat() if row.sent_at else None,
    }


class PaymentOptionCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    key: str = Field(..., min_length=2, max_length=48)
    label: str = Field(..., min_length=1, max_length=120)
    description: str = Field(default="", max_length=2000)
    amount_minor: int = Field(..., gt=0, le=MAX_AMOUNT_MINOR)
    currency: str = Field(default="USD", min_length=3, max_length=3)
    active: bool = True

    @field_validator("key")
    @classmethod
    def _key_shape(cls, value: str) -> str:
        key = value.strip().lower()
        if not _KEY.fullmatch(key):
            raise ValueError("key must be lower-case letters, digits and underscores")
        return key

    @field_validator("currency")
    @classmethod
    def _currency_shape(cls, value: str) -> str:
        code = value.strip().upper()
        if not _CURRENCY.fullmatch(code):
            raise ValueError("currency must be a 3-letter ISO code")
        return code


class PaymentOptionUpdate(BaseModel):
    """Re-pricing and retiring. `key` is deliberately absent: see the module docstring."""

    model_config = ConfigDict(extra="forbid")

    label: str | None = Field(default=None, min_length=1, max_length=120)
    description: str | None = Field(default=None, max_length=2000)
    amount_minor: int | None = Field(default=None, gt=0, le=MAX_AMOUNT_MINOR)
    currency: str | None = Field(default=None, min_length=3, max_length=3)
    active: bool | None = None

    @field_validator("currency")
    @classmethod
    def _currency_shape(cls, value: str | None) -> str | None:
        if value is None:
            return None
        code = value.strip().upper()
        if not _CURRENCY.fullmatch(code):
            raise ValueError("currency must be a 3-letter ISO code")
        return code


@router.get("/api/billing/payment-options")
async def list_payment_options(
    include_inactive: bool = Query(default=True),
    ctx: TenantContext = Depends(require_permission(Permission.BILLING_READ)),
    session: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    """This tenant's price list. Never another tenant's, and never a provider's."""
    query = select(PaymentOption).where(PaymentOption.tenant_id == ctx.tenant.id)
    if not include_inactive:
        query = query.where(PaymentOption.active.is_(True))
    rows = (await session.execute(query.order_by(PaymentOption.key))).scalars().all()
    return {"options": [_option_view(row) for row in rows], "count": len(rows)}


@router.post("/api/billing/payment-options", status_code=201)
async def create_payment_option(
    payload: PaymentOptionCreate,
    ctx: TenantContext = Depends(require_permission(Permission.BILLING_WRITE)),
    session: AsyncSession = Depends(get_session),
) -> Any:
    row = PaymentOption(
        tenant_id=ctx.tenant.id,
        key=payload.key,
        label=payload.label.strip(),
        description=payload.description,
        amount_minor=int(payload.amount_minor),
        currency=payload.currency,
        active=payload.active,
    )
    session.add(row)
    try:
        await session.commit()
    except IntegrityError:
        await session.rollback()
        # The unique index is the authority; a second option with the same key
        # would make "which price did the caller hear?" depend on row order.
        return _error(409, "PAYMENT_OPTION_EXISTS", f"An option {payload.key!r} already exists.")
    await session.refresh(row)
    return _option_view(row)


@router.patch("/api/billing/payment-options/{key}")
async def update_payment_option(
    key: str,
    payload: PaymentOptionUpdate,
    ctx: TenantContext = Depends(require_permission(Permission.BILLING_WRITE)),
    session: AsyncSession = Depends(get_session),
) -> Any:
    row = (
        await session.execute(
            select(PaymentOption).where(
                PaymentOption.tenant_id == ctx.tenant.id, PaymentOption.key == key.strip().lower()
            )
        )
    ).scalars().first()
    if row is None:
        return _error(404, "PAYMENT_OPTION_NOT_FOUND", "No such payment option.")

    changes = payload.model_dump(exclude_unset=True)
    for field, value in changes.items():
        if value is not None:
            setattr(row, field, value)
    row.updated_at = datetime.now(timezone.utc)
    await session.commit()
    await session.refresh(row)
    return _option_view(row)


@router.get("/api/billing/payment-links")
async def list_payment_links(
    limit: int = Query(default=50, ge=1, le=MAX_LIMIT),
    offset: int = Query(default=0, ge=0),
    status: str | None = Query(default=None),
    ctx: TenantContext = Depends(require_permission(Permission.BILLING_READ)),
    session: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    """Every link this tenant's agent created, newest first.

    This is the ledger behind "the agent says it sent me a link": it records what
    was created, for which call, and whether the text was accepted. It is **not** a
    payment record — no row here says money arrived.
    """
    conditions = [PaymentLink.tenant_id == ctx.tenant.id]
    if status:
        conditions.append(PaymentLink.status == status.strip().lower())
    rows = (
        await session.execute(
            select(PaymentLink)
            .where(*conditions)
            .order_by(PaymentLink.created_at.desc())
            .limit(limit)
            .offset(offset)
        )
    ).scalars().all()
    total = int(
        (
            await session.execute(
                select(func.count(PaymentLink.id)).where(*conditions)
            )
        ).scalar_one()
    )
    return {
        "links": [_link_view(row) for row in rows],
        "count": len(rows),
        "total": total,
        "note": "created and texted links only; nothing here states that a payment was made",
    }
