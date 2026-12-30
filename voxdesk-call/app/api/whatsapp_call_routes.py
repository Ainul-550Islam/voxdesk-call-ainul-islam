# File: app/api/whatsapp_call_routes.py — F5: WhatsApp Cloud calling webhook + bindings
"""WhatsApp Cloud calling: the webhook Meta calls, and the operator's bindings.

Meta's contract, in the order it happens:

* ``GET  /api/whatsapp/calls/webhook`` — the one-time subscription handshake.
  ``hub.mode=subscribe``, ``hub.verify_token``, and the challenge echoed back as
  **plain text** (a JSON-quoted challenge fails verification).
* ``POST /api/whatsapp/calls/webhook`` — every calling event. The body is signed
  with ``X-Hub-Signature-256``, an HMAC of the **raw bytes** with the app secret.
  Same URL, different product: ``messages`` webhooks arrive here too and are
  acknowledged and ignored, because a 400 to a field we do not consume makes Meta
  disable the subscription.

Three decisions worth naming, because each has a plausible wrong version:

1. **A bad signature is a 403 and nothing else happens.** No row is written, no
   call action is taken, and the body is not parsed before the check. The
   signature is computed over the raw body, so the bytes are read before
   ``json.loads`` — a verifier that hashes re-serialised JSON passes its own tests
   and rejects every real webhook.
2. **Duplicates answer 200.** Meta retries; the ledger's unique key decides
   whether anything is done. Answering 409 to a retry would make Meta retry again.
3. **An inbound call is rejected, not accepted.** See
   ``whatsapp_call_service.decide_action``: this build has no WebRTC media stack,
   so there is no SDP answer to give, and pre-accepting would connect the caller
   to silence. The status endpoint says so in the same words.
"""

from __future__ import annotations

import json
import uuid
from typing import Any

from fastapi import APIRouter, Depends, Query, Request, status
from fastapi.responses import JSONResponse, PlainTextResponse
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth.dependencies import Permission, TenantContext, require_permission
from app.core.config import settings
from app.db.session import get_session
from app.services import whatsapp_call_service as svc
from app.services.whatsapp_call_service import WhatsAppCallError
from app.telephony.provider_errors import ProviderConfigurationError, ProviderUnavailableError
from app.telephony.providers import whatsapp_meta
from app.telephony.providers.whatsapp_meta import WhatsAppSignatureError

router = APIRouter(tags=["whatsapp-calls"])


class BindingCreateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    phone_number_id: str = Field(..., min_length=1, max_length=64)
    display_number: str = Field(default="", max_length=32)
    label: str = Field(default="", max_length=120)
    agent_id: uuid.UUID | None = None
    enabled: bool = True


def _error(code: str, message: str) -> dict[str, dict[str, str]]:
    return {"detail": {"code": code, "message": message}, "error": {"code": code, "message": message}}


def _error_response(status_code: int, code: str, message: str) -> JSONResponse:
    return JSONResponse(status_code=status_code, content=_error(code, message))


def build_calling_client() -> whatsapp_meta.WhatsAppCloudCalling:
    """Construct the Graph client from settings.

    A module-level factory so the tests can replace exactly this seam and assert
    which action was requested, without a network and without patching httpx.
    """
    return whatsapp_meta.WhatsAppCloudCalling(
        access_token=settings.whatsapp_access_token,
        phone_number_id=settings.whatsapp_phone_number_id,
        graph_version=settings.whatsapp_graph_version,
        base_url=settings.whatsapp_graph_base_url,
    )


# --------------------------------------------------------------------------- #
# the webhook (anonymous, signature-authenticated)
# --------------------------------------------------------------------------- #

@router.get("/api/whatsapp/calls/webhook", response_class=PlainTextResponse)
async def verify_webhook(
    mode: str = Query(default="", alias="hub.mode"),
    token: str = Query(default="", alias="hub.verify_token"),
    challenge: str = Query(default="", alias="hub.challenge"),
) -> Any:
    """The subscription handshake. Echo the challenge as plain text, or refuse."""
    try:
        verified = whatsapp_meta.verify_challenge(
            mode=mode,
            token=token,
            challenge=challenge,
            expected_token=settings.whatsapp_verify_token,
        )
    except WhatsAppSignatureError as exc:
        return _error_response(exc.status_code, exc.code, exc.message)
    return PlainTextResponse(verified)


@router.post("/api/whatsapp/calls/webhook")
async def receive_webhook(request: Request, session: AsyncSession = Depends(get_session)) -> Any:
    """Every calling event: verify, dedupe, decide, act, acknowledge."""
    raw = await request.body()
    try:
        whatsapp_meta.verify_signature(
            raw, request.headers.get("x-hub-signature-256", ""), settings.whatsapp_app_secret
        )
    except WhatsAppSignatureError as exc:
        return _error_response(exc.status_code, exc.code, exc.message)

    try:
        payload = json.loads(raw or b"{}")
    except ValueError:
        return _error_response(400, "WHATSAPP_PAYLOAD_INVALID", "The webhook body is not JSON.")
    if not isinstance(payload, dict):
        return _error_response(400, "WHATSAPP_PAYLOAD_INVALID", "The webhook body is not an object.")

    events = whatsapp_meta.parse_webhook(payload)
    if not events:
        # `messages`, `statuses`, templates — same URL, not our product.
        return {"handled": 0, "ignored": "no_call_events"}

    config = svc.config_state(
        app_secret=settings.whatsapp_app_secret,
        access_token=settings.whatsapp_access_token,
        phone_number_id=settings.whatsapp_phone_number_id,
        verify_token=settings.whatsapp_verify_token,
    )
    results: list[dict[str, Any]] = []
    for event in events:
        binding = await svc.resolve_binding(
            session,
            phone_number_id=event.phone_number_id,
            e164_candidates=(event.from_number, event.to_number),
        )
        if binding is None:
            # Nothing to attribute the call to, and no tenant to write it under.
            results.append(
                {
                    "call_id": event.call_id,
                    "event": event.event,
                    "action": "none",
                    "action_status": "unknown_business_number",
                    "duplicate": False,
                }
            )
            continue

        seen = await svc.find_event(session, event)
        if seen is not None:
            # A retry. Answer 200, do nothing, and say so — Meta has no
            # exactly-once delivery, so this is normal traffic.
            results.append(
                {
                    "call_id": event.call_id,
                    "event": event.event,
                    "action": seen.action,
                    "action_status": seen.action_status,
                    "duplicate": True,
                }
            )
            continue

        action, action_status = svc.decide_action(
            event,
            media_bridge_enabled=settings.whatsapp_media_bridge_enabled,
            provider_configured=bool(config["call_control_ready"]),
        )
        if action != "none":
            try:
                client = build_calling_client()
                await client.reject(call_id=event.call_id)
            except ProviderConfigurationError:
                action, action_status = "none", "provider_not_configured"
            except ProviderUnavailableError:
                action, action_status = "none", "provider_unavailable"

        row, created = await svc.record_event(
            session,
            tenant_id=binding.tenant_id,
            binding=binding,
            event=event,
            action=action,
            action_status=action_status,
        )
        results.append(
            {
                "call_id": event.call_id,
                "event": event.event,
                "action": row.action,
                "action_status": row.action_status,
                "duplicate": not created,
            }
        )

    await session.commit()
    return {"handled": len(results), "events": results}


# --------------------------------------------------------------------------- #
# operator side
# --------------------------------------------------------------------------- #

@router.get("/api/whatsapp/calls/bindings")
async def list_bindings(
    ctx: TenantContext = Depends(require_permission(Permission.CALL_READ)),
    session: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    rows = await svc.list_bindings(session, tenant_id=ctx.tenant.id)
    return {"items": [svc.binding_view(row) for row in rows], "count": len(rows)}


@router.post("/api/whatsapp/calls/bindings", status_code=status.HTTP_201_CREATED)
async def create_binding(
    payload: BindingCreateRequest,
    ctx: TenantContext = Depends(require_permission(Permission.CALL_WRITE)),
    session: AsyncSession = Depends(get_session),
) -> Any:
    try:
        row = await svc.create_binding(
            session,
            tenant_id=ctx.tenant.id,
            phone_number_id=payload.phone_number_id,
            display_number=payload.display_number,
            agent_id=payload.agent_id,
            environment_id=ctx.environment_id,
            label=payload.label,
            created_by=ctx.user_id,
        )
        if not payload.enabled:
            row.enabled = False
        await session.commit()
    except WhatsAppCallError as exc:
        await session.rollback()
        return _error_response(exc.status_code, exc.code, exc.message)
    return svc.binding_view(row)


@router.delete("/api/whatsapp/calls/bindings/{binding_id}")
async def delete_binding(
    binding_id: uuid.UUID,
    ctx: TenantContext = Depends(require_permission(Permission.CALL_WRITE)),
    session: AsyncSession = Depends(get_session),
) -> Any:
    try:
        await svc.delete_binding(session, tenant_id=ctx.tenant.id, binding_id=binding_id)
        await session.commit()
    except WhatsAppCallError as exc:
        await session.rollback()
        return _error_response(exc.status_code, exc.code, exc.message)
    return {"deleted": True, "id": str(binding_id)}


@router.get("/api/whatsapp/calls/status")
async def calling_status(
    ctx: TenantContext = Depends(require_permission(Permission.CALL_READ)),
    session: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    """What is configured, what is bound, and what this build cannot do.

    The last part is the point: ``media_bridge: false`` is a product fact, not a
    deployment mistake, and an operator who reads this page should learn it here
    rather than by calling their own number and hearing nothing.
    """
    config = svc.config_state(
        app_secret=settings.whatsapp_app_secret,
        access_token=settings.whatsapp_access_token,
        phone_number_id=settings.whatsapp_phone_number_id,
        verify_token=settings.whatsapp_verify_token,
    )
    rows = await svc.list_bindings(session, tenant_id=ctx.tenant.id)
    return {
        "configured": config,
        "bound_numbers": len(rows),
        "media_bridge": whatsapp_meta.MEDIA_BRIDGE_IMPLEMENTED,
        "capabilities": whatsapp_meta.capabilities(),
    }
