# File: app/api/call_link_routes.py — public call links (P11)
"""Call-link API: the dashboard's CRUD and the public page's two endpoints.

Authenticated (dashboard, API key or operator JWT):

* ``POST   /api/call-links``                    create (returns the public key once)
* ``GET    /api/call-links``                    list, with today's measured usage
* ``GET    /api/call-links/{link_id}``          one link
* ``PATCH  /api/call-links/{link_id}``          retune limits, label, language
* ``POST   /api/call-links/{link_id}/rotate``   new slug + new key (old URL dies)
* ``POST   /api/call-links/{link_id}/disable``  kill switch (revokes the key)
* ``GET    /api/call-links/{link_id}/qr.png``   printable QR (PNG bytes)

Public (the page at ``/c/<slug>``, no login):

* ``GET  /api/public/call-links/{slug}``         what the page may show
* ``POST /api/public/call-links/{slug}/calls``   start the call (caps enforced here)

Two refusals deserve a note. A disabled link answers **410**, not 404: the person
holding a poster needs to know the link was switched off, not that they typed it
wrong. An origin that is not on the link's key answers **403**; the page shows the
"open in Chrome/Safari" help instead of pretending the call started.
"""

from __future__ import annotations

import uuid
from typing import Any

from fastapi import APIRouter, Depends, Header, Request, status
from fastapi.responses import JSONResponse, Response
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth.dependencies import Permission, TenantContext, require_permission
from app.core.rate_limit import client_ip as client_ip_from_request
from app.db.session import get_session
from app.services import public_auth_boundary_service as _boundary_svc
from app.services.call_link_service import (
    CallLinkError,
    create_call_link,
    disable_call_link,
    find_link_by_slug,
    get_call_link,
    link_status,
    list_call_links,
    public_link_config,
    rotate_call_link,
    call_link_public_url,
    start_link_call,
    update_call_link,
)
from app.services.qr_service import call_link_qr_png
from app.services.public_origin_service import extract_request_origin
from app.telephony.web_call import WebCallSecurityError

router = APIRouter(tags=["call-links"])

#: The public page and its two endpoints answer `vdpk_*` keys on the widget
#: boundary; the *page* itself is served by Next.js, so only these paths need the
#: exemption. Registering them keeps every private `/api/*` route closed to a
#: public key.
for _prefix in (
    "/api/public/call-links",
    "/c",
):
    if _prefix not in _boundary_svc.PUBLIC_WIDGET_PREFIX_ROUTES:
        _boundary_svc.PUBLIC_WIDGET_PREFIX_ROUTES = (
            *_boundary_svc.PUBLIC_WIDGET_PREFIX_ROUTES,
            _prefix,
        )


def _error(exc: CallLinkError) -> JSONResponse:
    return JSONResponse(  # type: ignore[return-value]
        status_code=exc.status_code,
        content={
            "detail": {"code": exc.code, "message": exc.message},
            "error": {"code": exc.code, "message": exc.message},
        },
    )


# ------------------------------------------------------------------ models ---


class CallLinkCreateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    agent_id: str = Field(..., min_length=1, max_length=120)
    label: str = Field(default="", max_length=160)
    language: str = Field(default="auto", pattern="^(auto|bn|en)$")
    max_call_seconds: int = Field(default=600, ge=30, le=1800)
    daily_minutes_cap: int = Field(default=60, ge=1, le=600)
    recording_notice: bool = True
    #: Extra origins this link may be used from, beyond the hosted page origin.
    page_origins: list[str] = Field(default_factory=list, max_length=20)


class CallLinkUpdateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    label: str | None = Field(default=None, max_length=160)
    language: str | None = Field(default=None, pattern="^(auto|bn|en)$")
    max_call_seconds: int | None = Field(default=None, ge=30, le=1800)
    daily_minutes_cap: int | None = Field(default=None, ge=1, le=600)
    recording_notice: bool | None = None


class PublicCallRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    #: The page sends the language it rendered in, so the agent opens in it.
    language: str | None = Field(default=None, pattern="^(auto|bn|en)$")
    dynamic_vars: dict[str, Any] = Field(default_factory=dict)
    metadata: dict[str, Any] = Field(default_factory=dict)


# ------------------------------------------------------------ authenticated ---


@router.post("/api/call-links", status_code=status.HTTP_201_CREATED)
async def create_call_link_endpoint(
    payload: CallLinkCreateRequest,
    ctx: TenantContext = Depends(require_permission(Permission.CALL_WRITE)),
    session: AsyncSession = Depends(get_session),
) -> Any:
    """Create a call link and its dedicated public key (returned once)."""
    try:
        link, public_key = await create_call_link(
            session,
            tenant=ctx.tenant,
            agent_id=payload.agent_id,
            label=payload.label,
            language=payload.language,
            max_call_seconds=payload.max_call_seconds,
            daily_minutes_cap=payload.daily_minutes_cap,
            recording_notice=payload.recording_notice,
            page_origins=payload.page_origins,
            actor_user_id=ctx.user_id,
            actor_email=ctx.user.email,
            environment_id=ctx.environment_id,
        )
        body = await link_status(session, tenant=ctx.tenant, link=link)
    except CallLinkError as exc:
        return _error(exc)
    body["public_key"] = public_key
    body["public_key_note"] = (
        "Shown once. The call page uses it; it cannot be read back later."
    )
    return body


@router.get("/api/call-links")
async def list_call_links_endpoint(
    ctx: TenantContext = Depends(require_permission(Permission.CALL_READ)),
    session: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    links = await list_call_links(session, tenant_id=ctx.tenant_id)
    rows = [await link_status(session, tenant=ctx.tenant, link=link) for link in links]
    return {
        "items": rows,
        "count": len(rows),
        "total_minutes_used_today": round(
            sum(row["usage"]["minutes_used"] for row in rows), 2
        ),
    }


@router.get("/api/call-links/{link_id}")
async def get_call_link_endpoint(
    link_id: uuid.UUID,
    ctx: TenantContext = Depends(require_permission(Permission.CALL_READ)),
    session: AsyncSession = Depends(get_session),
) -> Any:
    try:
        link = await get_call_link(session, tenant_id=ctx.tenant_id, link_id=link_id)
    except CallLinkError as exc:
        return _error(exc)
    return await link_status(session, tenant=ctx.tenant, link=link)


@router.patch("/api/call-links/{link_id}")
async def update_call_link_endpoint(
    link_id: uuid.UUID,
    payload: CallLinkUpdateRequest,
    ctx: TenantContext = Depends(require_permission(Permission.CALL_WRITE)),
    session: AsyncSession = Depends(get_session),
) -> Any:
    try:
        link = await get_call_link(session, tenant_id=ctx.tenant_id, link_id=link_id)
        link = await update_call_link(
            session,
            tenant=ctx.tenant,
            link=link,
            label=payload.label,
            language=payload.language,
            max_call_seconds=payload.max_call_seconds,
            daily_minutes_cap=payload.daily_minutes_cap,
            recording_notice=payload.recording_notice,
            actor_email=ctx.user.email,
        )
    except CallLinkError as exc:
        return _error(exc)
    return await link_status(session, tenant=ctx.tenant, link=link)


@router.post("/api/call-links/{link_id}/rotate")
async def rotate_call_link_endpoint(
    link_id: uuid.UUID,
    ctx: TenantContext = Depends(require_permission(Permission.CALL_WRITE)),
    session: AsyncSession = Depends(get_session),
) -> Any:
    """New slug, new key. The URL in the poster stops working immediately."""
    try:
        link = await get_call_link(session, tenant_id=ctx.tenant_id, link_id=link_id)
        link, public_key = await rotate_call_link(
            session,
            tenant=ctx.tenant,
            link=link,
            actor_user_id=ctx.user_id,
            actor_email=ctx.user.email,
        )
        body = await link_status(session, tenant=ctx.tenant, link=link)
    except CallLinkError as exc:
        return _error(exc)
    body["public_key"] = public_key
    return body


@router.post("/api/call-links/{link_id}/disable")
async def disable_call_link_endpoint(
    link_id: uuid.UUID,
    ctx: TenantContext = Depends(require_permission(Permission.CALL_WRITE)),
    session: AsyncSession = Depends(get_session),
) -> Any:
    try:
        link = await get_call_link(session, tenant_id=ctx.tenant_id, link_id=link_id)
        link = await disable_call_link(
            session,
            tenant=ctx.tenant,
            link=link,
            actor_user_id=ctx.user_id,
            actor_email=ctx.user.email,
        )
    except CallLinkError as exc:
        return _error(exc)
    return await link_status(session, tenant=ctx.tenant, link=link)


@router.get("/api/call-links/{link_id}/qr.png")
async def call_link_qr_endpoint(
    link_id: uuid.UUID,
    ctx: TenantContext = Depends(require_permission(Permission.CALL_READ)),
    session: AsyncSession = Depends(get_session),
) -> Any:
    """The link's QR code as a PNG, for printing or pasting into a poster.

    Served from the API rather than rendered in the browser so the printable
    code and the page's inline code are the same symbol from the same encoder.
    """
    try:
        link = await get_call_link(session, tenant_id=ctx.tenant_id, link_id=link_id)
    except CallLinkError as exc:
        return _error(exc)
    url = call_link_public_url(link)
    return Response(
        content=call_link_qr_png(url),
        media_type="image/png",
        headers={"Content-Disposition": f'inline; filename="call-link-{link.slug}.png"'},
    )


# ------------------------------------------------------------------- public ---


@router.get("/api/public/call-links/{slug}")
async def public_call_link_config_endpoint(
    slug: str,
    request: Request,
    session: AsyncSession = Depends(get_session),
) -> Any:
    """Everything the public page needs, and nothing it does not."""
    origin = extract_request_origin(
        origin_header=request.headers.get("origin"),
        referer_header=request.headers.get("referer"),
        explicit_origin=None,
    )
    try:
        return await public_link_config(session, slug=slug, origin=origin)
    except CallLinkError as exc:
        return _error(exc)


@router.post("/api/public/call-links/{slug}/calls", status_code=status.HTTP_201_CREATED)
async def start_public_call_endpoint(
    slug: str,
    payload: PublicCallRequest,
    request: Request,
    x_voxdesk_public_key: str | None = Header(default=None, alias="X-VoxDesk-Public-Key"),
    session: AsyncSession = Depends(get_session),
) -> Any:
    """Start a call from a public link, with every cap enforced server-side.

    The link's own key is *not* required from the browser: the link row holds it,
    the request carries only the slug, and the API decides everything else. That
    keeps the credential out of the page source.
    """
    origin = extract_request_origin(
        origin_header=request.headers.get("origin"),
        referer_header=request.headers.get("referer"),
        explicit_origin=None,
    )
    ip = client_ip_from_request(request)

    link = await find_link_by_slug(session, slug)
    if link is None:
        return _error(
            CallLinkError("CALL_LINK_NOT_FOUND", "This call link does not exist.", status_code=404)
        )
    try:
        return await start_link_call(
            session,
            link=link,
            origin=origin,
            client_ip=ip,
            language=payload.language,
            dynamic_vars=payload.dynamic_vars,
            metadata=payload.metadata,
        )
    except CallLinkError as exc:
        return _error(exc)
    except WebCallSecurityError as exc:
        return JSONResponse(  # type: ignore[return-value]
            status_code=exc.status_code,
            content={
                "detail": {"code": exc.code, "message": exc.message},
                "error": {"code": exc.code, "message": exc.message},
            },
        )
