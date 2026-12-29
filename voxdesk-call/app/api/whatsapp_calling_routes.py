# File: app/api/whatsapp_calling_routes.py — WhatsApp Business Calling setup (P12)
"""WhatsApp calling API for the dashboard.

Authenticated only (API key or operator JWT — a public key never reaches these
routes; `/api/whatsapp-calling` is not on the widget boundary):

* ``GET  /api/whatsapp-calling``                     the whole setup state
* ``PUT  /api/whatsapp-calling/sender``              save the sender number + Sender SID
* ``POST /api/whatsapp-calling/voice-application``   set ``voice_application_sid`` via the Senders API
* ``POST /api/whatsapp-calling/setup-check``         re-measure against Twilio (no writes)
* ``POST /api/whatsapp-calling/call-button``         send the approved "Call now" template
* ``POST /api/whatsapp-calling/call-permission``     send the call-permission request template

The send endpoints refuse while the setup is incomplete and say which item is
missing, because a template sent from a sender with no voice endpoint produces a
button that opens WhatsApp's dialler and fails — the customer sees a dead button
and the operator sees nothing.
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth.dependencies import Permission, TenantContext, require_permission
from app.db.session import get_session
from app.messaging.channels.base import (
    ChannelDeliveryError,
    ChannelNotConfiguredError,
)
from app.messaging.channels.twilio_whatsapp import TwilioWhatsAppAdapter
from app.services import whatsapp_calling_service as svc

router = APIRouter(tags=["whatsapp-calling"])


def _error(code: str, message: str, status_code: int) -> JSONResponse:
    return JSONResponse(  # type: ignore[return-value]
        status_code=status_code,
        content={
            "detail": {"code": code, "message": message},
            "error": {"code": code, "message": message},
        },
    )


# ------------------------------------------------------------------ models ---


class SenderSaveRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    #: E.164 as the operator typed it; the service normalises and validates.
    e164: str = Field(..., min_length=8, max_length=32)
    #: Twilio WhatsApp Sender SID (``XE…``). Optional so the number can be saved
    #: before the sender finishes Meta verification.
    sender_sid: str = Field(default="", max_length=80)
    friendly_name: str | None = Field(default=None, max_length=120)


class VoiceApplicationRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    #: TwiML Application SID (``AP…``) whose Voice Request URL is /telephony/voice.
    voice_application_sid: str = Field(..., min_length=34, max_length=34)


class CallButtonRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    to_number: str = Field(..., min_length=8, max_length=32)
    #: Optional override for the approved content template (``HX…``).
    content_sid: str | None = Field(default=None, max_length=34)


# ------------------------------------------------------------------ routes ---


@router.get("/api/whatsapp-calling")
async def get_whatsapp_calling(
    ctx: TenantContext = Depends(require_permission(Permission.CALL_READ)),
    session: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    return await svc.setup_state(session, tenant=ctx.tenant)


@router.put("/api/whatsapp-calling/sender")
async def save_whatsapp_sender(
    payload: SenderSaveRequest,
    ctx: TenantContext = Depends(require_permission(Permission.CALL_WRITE)),
    session: AsyncSession = Depends(get_session),
) -> Any:
    """Store the sender as a tenant number with the ``whatsapp`` capability."""
    try:
        await svc.save_sender_number(
            session,
            tenant=ctx.tenant,
            e164=payload.e164,
            sender_sid=payload.sender_sid.strip(),
            friendly_name=payload.friendly_name,
            environment_id=ctx.environment_id,
        )
        await session.commit()
    except svc.WhatsAppCallingError as exc:
        await session.rollback()
        return _error(exc.code, exc.message, exc.status_code)
    return await svc.setup_state(session, tenant=ctx.tenant)


@router.post("/api/whatsapp-calling/voice-application")
async def set_voice_application(
    payload: VoiceApplicationRequest,
    ctx: TenantContext = Depends(require_permission(Permission.CALL_WRITE)),
    session: AsyncSession = Depends(get_session),
) -> Any:
    """Activate WhatsApp calling on the sender: one Senders API write, then re-read.

    Twilio refuses the write below a 2,000-conversation messaging limit. That
    refusal is passed through verbatim (502 with Twilio's message) instead of
    being softened into "try again", because the fix is Meta verification and
    nothing this server can do.
    """
    row = await svc.sender_row(session, ctx.tenant_id)
    if row is None or not row.provider_sid.startswith("XE"):
        return _error(
            "sender_not_saved",
            "Save the WhatsApp sender number and its Sender SID (XE…) first.",
            409,
        )
    try:
        await svc.set_voice_application_sid(row.provider_sid, payload.voice_application_sid)
    except svc.WhatsAppCallingError as exc:
        return _error(exc.code, exc.message, exc.status_code)
    return await svc.setup_state(session, tenant=ctx.tenant)


@router.post("/api/whatsapp-calling/setup-check")
async def run_setup_check(
    ctx: TenantContext = Depends(require_permission(Permission.CALL_READ)),
    session: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    """Re-measure everything against Twilio. Reads only; nothing is cached.

    There is no stored "setup complete" flag anywhere in this feature: the
    dashboard asks this endpoint, which asks Twilio, every time. A cached flag
    would be the one thing standing between a customer and a dead call button.
    """
    return await svc.setup_state(session, tenant=ctx.tenant)


@router.post("/api/whatsapp-calling/call-button")
async def send_call_button(
    payload: CallButtonRequest,
    ctx: TenantContext = Depends(require_permission(Permission.CALL_WRITE)),
    session: AsyncSession = Depends(get_session),
) -> Any:
    """Send the approved content template that carries the ``VOICE_CALL`` button."""
    state = await svc.setup_state(session, tenant=ctx.tenant)
    if not state["can_send_call_button"]:
        blocking = [
            item["key"] for item in state["checklist"] if item["blocking"] and not item["done"]
        ]
        return _error(
            "whatsapp_calling_not_ready",
            "The sender is not ready to receive calls yet: " + ", ".join(blocking or ["unknown"]),
            409,
        )
    adapter = TwilioWhatsAppAdapter()
    try:
        result = await adapter.send_voice_call_button(
            to_number=payload.to_number,
            content_sid=payload.content_sid,
            from_number=(state["sender"] or {}).get("e164"),
        )
    except ChannelNotConfiguredError as exc:
        return _error("whatsapp_template_not_configured", str(exc), 409)
    except ChannelDeliveryError as exc:
        return _error("whatsapp_delivery_failed", str(exc), 502)
    return {
        "sent": True,
        "provider_message_id": result.provider_message_id,
        "status": result.status,
        "to_address": result.to_address,
        "from_address": result.from_address,
    }


@router.post("/api/whatsapp-calling/call-permission")
async def send_call_permission(
    payload: CallButtonRequest,
    ctx: TenantContext = Depends(require_permission(Permission.CALL_WRITE)),
    session: AsyncSession = Depends(get_session),
) -> Any:
    """Ask the consumer to allow a business-initiated call.

    Meta requires that permission before the business may dial a WhatsApp user;
    the answer arrives on the sender's **messaging** webhook as
    ``Body=VOICE_CALL_REQUEST`` with ``ButtonPayload=ACCEPTED|REJECTED``.
    """
    row = await svc.sender_row(session, ctx.tenant_id)
    if row is None:
        return _error("sender_not_saved", "Save the WhatsApp sender number first.", 409)
    adapter = TwilioWhatsAppAdapter()
    try:
        result = await adapter.send_call_permission_request(
            to_number=payload.to_number,
            content_sid=payload.content_sid,
            from_number=row.e164,
        )
    except ChannelNotConfiguredError as exc:
        return _error("whatsapp_template_not_configured", str(exc), 409)
    except ChannelDeliveryError as exc:
        return _error("whatsapp_delivery_failed", str(exc), 502)
    return {
        "sent": True,
        "provider_message_id": result.provider_message_id,
        "status": result.status,
        "note": "The answer arrives on the sender's messaging webhook as ButtonPayload=ACCEPTED|REJECTED.",
    }
