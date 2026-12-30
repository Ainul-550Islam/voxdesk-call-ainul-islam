# File: app/api/call_link_routes.py — F3: public call links + QR
"""Shareable public call links: create, list, revoke, QR, and the public side.

Operator endpoints (tenant session, RBAC):

* ``POST   /api/call-links``                     — create a link, returns the key **once**
* ``GET    /api/call-links``                     — list this tenant's links
* ``POST   /api/call-links/{link_id}/revoke``    — revoke immediately

Public endpoints (the link key is the credential, never a tenant session):

* ``GET    /api/public/call-links/{public_key}``          — the minimum a visitor may know
* ``GET    /api/public/call-links/{public_key}/qr.png``   — QR for the share URL
* ``POST   /api/public/call-links/{public_key}/session``  — start a web call, spend one call
  from the link's daily allowance

Why the QR is rendered from the *key* and not from the row: only the SHA-256 hash
of a link is stored, so the server cannot reproduce the plaintext afterwards. An
"operator QR" endpoint that encoded the key prefix would look right and scan
wrong — a fake. The QR therefore lives on the public side, where the key is
presented as the credential, exactly like the call page itself, and it encodes
the real share URL.

Two properties the tests pin: the plaintext key appears exactly once (the create
response) and never in a listing or a log; and the daily cap is spent
**server-side before** a call exists, so a visitor cannot raise it by asking twice.
"""

from __future__ import annotations

import uuid
from typing import Any

from fastapi import APIRouter, Depends, Request, status
from fastapi.responses import JSONResponse, Response
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth.dependencies import Permission, TenantContext, require_permission
from app.core.rate_limit import client_ip as client_ip_from_request
from app.core.rate_limit import rate_limit
from app.db.models import Tenant
from app.db.session import get_session
from app.services import call_link_service as links
from app.services.call_link_service import CallLinkError
from app.services.public_origin_service import extract_request_origin
from app.telephony.web_call import (
    DEFAULT_WEB_CALL_TTL_SECONDS,
    WebCallSecurityError,
    create_web_call,
)

router = APIRouter(tags=["call-links"])

#: How many public requests one IP may make per minute. The link's own daily cap
#: bounds the tenant's spend; this bounds a single client's noise.
PUBLIC_REQUESTS_PER_MINUTE = 30


class CallLinkCreateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    agent_id: str = Field(..., min_length=1, max_length=120)
    label: str = Field(default="", max_length=200)
    max_call_seconds: int | None = Field(default=None, ge=30, le=3600)
    daily_call_cap: int | None = Field(default=None, ge=1, le=5000)
    allowed_origins: list[str] = Field(default_factory=list)
    expires_in_days: int | None = Field(default=None, ge=1, le=365)


class CallLinkRevokeRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    reason: str = Field(default="", max_length=255)


class PublicCallSessionRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    transport: str = Field(default="websocket", pattern="^(websocket|webrtc)$")
    origin: str | None = Field(default=None, max_length=255)


def _error(exc: CallLinkError) -> JSONResponse:
    """One error shape for both audiences: `detail` and `error` carry the same body."""
    body = {"code": exc.code, "message": exc.message}
    return JSONResponse(status_code=exc.status_code, content={"detail": body, "error": body})


def _error_body(code: str, message: str) -> dict[str, dict[str, str]]:
    return {"detail": {"code": code, "message": message}, "error": {"code": code, "message": message}}


async def _public_throttle(request: Request, scope: str) -> JSONResponse | None:
    """Per-IP throttle for the anonymous endpoints. Returns a response to send, or None."""
    ip = client_ip_from_request(request) or "unknown"
    allowed = await rate_limit(
        f"call-link:{scope}:{ip}", limit=PUBLIC_REQUESTS_PER_MINUTE, window=60.0
    )
    if allowed:
        return None
    return JSONResponse(
        status_code=429,
        content=_error_body("RATE_LIMITED", "Too many requests. Please slow down."),
    )


# --------------------------------------------------------------------------- #
# operator side
# --------------------------------------------------------------------------- #

@router.post("/api/call-links", status_code=status.HTTP_201_CREATED)
async def create_call_link(
    payload: CallLinkCreateRequest,
    ctx: TenantContext = Depends(require_permission(Permission.CALL_WRITE)),
    session: AsyncSession = Depends(get_session),
) -> Any:
    """Create a public call link. The response contains the key — the only time it exists."""
    try:
        link, raw_key = await links.create_link(
            session,
            tenant_id=ctx.tenant.id,
            agent_id=payload.agent_id,
            label=payload.label,
            environment_id=ctx.environment_id,
            max_call_seconds=payload.max_call_seconds,
            daily_call_cap=payload.daily_call_cap,
            allowed_origins=payload.allowed_origins,
            expires_in_days=payload.expires_in_days,
            created_by=ctx.user_id,
        )
        await session.commit()
    except CallLinkError as exc:
        await session.rollback()
        return _error(exc)
    url = links.public_url(raw_key)
    body = links.admin_view(link, raw_url=url)
    body["key"] = raw_key                       # returned once; never stored in plaintext
    body["qr_png_url"] = f"/api/public/call-links/{raw_key}/qr.png"
    body["public_metadata_url"] = f"/api/public/call-links/{raw_key}"
    return body


@router.get("/api/call-links")
async def list_call_links(
    include_revoked: bool = False,
    ctx: TenantContext = Depends(require_permission(Permission.CALL_READ)),
    session: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    """List this tenant's links. Revoked links are hidden unless asked for."""
    rows = await links.list_links(
        session, tenant_id=ctx.tenant.id, include_revoked=bool(include_revoked)
    )
    return {
        "items": [links.admin_view(row) for row in rows],
        "count": len(rows),
        "include_revoked": bool(include_revoked),
    }


@router.post("/api/call-links/{link_id}/revoke")
async def revoke_call_link(
    link_id: uuid.UUID,
    payload: CallLinkRevokeRequest,
    ctx: TenantContext = Depends(require_permission(Permission.CALL_WRITE)),
    session: AsyncSession = Depends(get_session),
) -> Any:
    """Revoke a link. The next request that presents it is refused with 410."""
    try:
        link = await links.revoke_link(
            session,
            tenant_id=ctx.tenant.id,
            link_id=link_id,
            revoked_by=ctx.user_id,
            reason=payload.reason,
        )
        await session.commit()
    except CallLinkError as exc:
        await session.rollback()
        return _error(exc)
    return links.admin_view(link)


# --------------------------------------------------------------------------- #
# public side — the link key is the credential
# --------------------------------------------------------------------------- #

@router.get("/api/public/call-links/{public_key}")
async def public_call_link_metadata(
    public_key: str,
    request: Request,
    session: AsyncSession = Depends(get_session),
) -> Any:
    """The minimum a visitor needs to render the call page. No tenant data."""
    throttled = await _public_throttle(request, "meta")
    if throttled is not None:
        return throttled
    try:
        link = await links.resolve_public_key(session, public_key)
    except CallLinkError as exc:
        return _error(exc)
    return links.public_metadata(link)


@router.get("/api/public/call-links/{public_key}/qr.png")
async def public_call_link_qr(
    public_key: str,
    request: Request,
    scale: int = 6,
    session: AsyncSession = Depends(get_session),
) -> Any:
    """QR PNG for the share URL. Only a live link renders; a revoked one is 410."""
    throttled = await _public_throttle(request, "qr")
    if throttled is not None:
        return throttled
    try:
        link = await links.resolve_public_key(session, public_key)
        url = links.public_url(
            str(public_key).strip(), base_url=str(request.base_url).rstrip("/")
        )
        png = links.qr_png(url, scale=max(2, min(int(scale), 20)))
    except CallLinkError as exc:
        return _error(exc)
    return Response(
        content=png,
        media_type="image/png",
        headers={
            # `private`: a shared proxy must not hand this QR to another visitor.
            "Cache-Control": "private, max-age=300",
            "Content-Disposition": f'inline; filename="call-link-{link.key_prefix}.png"',
        },
    )


@router.post("/api/public/call-links/{public_key}/session", status_code=status.HTTP_201_CREATED)
async def public_call_link_session(
    public_key: str,
    payload: PublicCallSessionRequest,
    request: Request,
    session: AsyncSession = Depends(get_session),
) -> Any:
    """Start a web call for a link, spending one call from today's allowance."""
    throttled = await _public_throttle(request, "session")
    if throttled is not None:
        return throttled
    try:
        link = await links.resolve_public_key(session, public_key)
        if links.remaining_today(link) <= 0:
            raise CallLinkError(
                429,
                "CALL_LINK_DAILY_CAP_REACHED",
                "This call link has reached its limit for today. Please try again tomorrow.",
            )
        tenant = await session.get(Tenant, link.tenant_id)
        if tenant is None:
            raise CallLinkError(404, "CALL_LINK_NOT_FOUND", "Call link not found.")
        origin = extract_request_origin(
            origin_header=request.headers.get("origin"),
            referer_header=request.headers.get("referer"),
            explicit_origin=payload.origin,
        )
        call = await create_web_call(
            session,
            tenant=tenant,
            agent_id=link.agent_id,
            environment_id=link.environment_id,
            origin=origin,
            allowed_origins=list(link.allowed_origins or ()) or None,
            ttl_seconds=min(int(link.max_call_seconds), int(DEFAULT_WEB_CALL_TTL_SECONDS)),
            transport=payload.transport,
            actor_user_id=link.created_by,
        )
        remaining = await links.consume_daily_quota(
            session, link, client_ip=client_ip_from_request(request)
        )
        await session.commit()
    except CallLinkError as exc:
        await session.rollback()
        return _error(exc)
    except WebCallSecurityError as exc:
        await session.rollback()
        return JSONResponse(
            status_code=exc.status_code,
            content=_error_body(exc.code, exc.message),
        )
    call["max_call_seconds"] = int(link.max_call_seconds)
    call["daily_remaining"] = remaining
    return call
