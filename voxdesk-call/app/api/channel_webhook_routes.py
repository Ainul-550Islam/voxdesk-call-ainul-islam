# File: app/api/channel_webhook_routes.py — F7: the public Telegram webhook
"""Public channel webhooks that are not Twilio-shaped.

Two products share this module because they share a shape: an anonymous webhook that
authenticates itself with a credential the provider put in the request.

* `GET/POST /api/channels/webhook/telegram` (F7) — secret-token header.
* `GET/POST /api/channels/webhook/messenger` (F8) — Meta's `X-Hub-Signature-256`
  HMAC over the raw body, plus the standard `hub.*` handshake. Messenger signs
  where Telegram does not, so the two handlers deliberately do not share an
  authenticator; only the shared primitive in `app/core/webhook_signature.py`.

The security model is not the one the SMS adapters use. Twilio signs a form with
HMAC-SHA1 and Vonage signs the body; **Telegram signs nothing**. The proof is an
`X-Telegram-Bot-Api-Secret-Token` header that Telegram echoes from the
`secret_token` this deployment gave `setWebhook`, so:

* no configured secret → **409**, never "accept anyway" (a public URL anybody can
  POST to is not a webhook);
* header missing or different → **403**, body untouched, nothing written;
* correct header → parsed, de-duplicated by `update_id`, and answered **200**.

The 200 is not politeness: Telegram retries anything that is not 2xx, so a
permanent 4xx for an update we simply do not handle (`callback_query`,
`edited_message`, a sticker) would make Telegram redeliver it forever.

Voice notes reuse F6 rather than re-implementing it: `voice`/`audio`/audio-`document`
arrive as a `file_id`, `getFile` turns that into a short-lived download path, and the
bytes go to the same transcriber the WhatsApp path uses — after the same keyword
normalisation, so a spoken "Stop." is treated as STOP here too.

One honest gap, stated in the response body rather than hidden: a Telegram chat has
no E.164 identity, so `dnc_applied` is always `false`. Opting out is recognised and
answered, but persisting it in the phone-number DNC list would mean inventing a
number, and a per-chat suppression table is follow-up work.
"""

from __future__ import annotations

import hmac
import json
from typing import Any

from fastapi import APIRouter, Depends, Query, Request
from fastapi.responses import JSONResponse, PlainTextResponse
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.db.enterprise_models import MessageChannel
from app.db.models import MessageWebhookReceipt
from app.db.session import get_session
from app.messaging import voice_notes
from app.messaging.channels import get_channel_adapter, media_hosts_from_config
from app.messaging.channels.base import (
    ChannelAdapterError,
    ChannelDeliveryError,
    ChannelNotConfiguredError,
    classify_compliance_keyword,
)

router = APIRouter(tags=["channel-webhooks"])


def _error(status_code: int, code: str, message: str) -> JSONResponse:
    body = {"code": code, "message": message}
    return JSONResponse(status_code=status_code, content={"detail": body, "error": body})


async def _telegram_tenant_id(session: AsyncSession) -> Any:
    """The tenant that owns the active Telegram bot.

    Telegram has no destination address to look up — one bot token belongs to one
    business — so the first active Telegram channel is the mapping. A second active
    bot row would be an operator error; it is not silently resolved here.
    """
    row = await session.scalar(
        select(MessageChannel)
        .where(
            MessageChannel.channel_type == "telegram",
            MessageChannel.provider == "telegram",
            MessageChannel.is_active.is_(True),
        )
        .order_by(MessageChannel.created_at.asc())
    )
    return row.tenant_id if row is not None else None


async def _transcribe_telegram_voice(
    adapter, event, *, api_key: str
) -> tuple[str, str]:
    """`file_id` → words. Returns ``(spoken_text, problem)``; one of them is empty."""
    if not event.voice_note_file_id:
        return "", ""
    try:
        url = await adapter.get_file(event.voice_note_file_id)
        audio, served_type = await voice_notes.download_bot_api_audio(url)
        transcript = await voice_notes.transcribe(
            audio,
            content_type=served_type or event.voice_note_content_type or "audio/ogg",
            api_key=api_key,
            model=settings.voice_note_stt_model,
            language=settings.voice_note_language,
        )
    except (voice_notes.VoiceNoteError, ChannelDeliveryError):
        return "", "voice_note_unreadable"
    if not transcript.text:
        return "", "voice_note_silent"
    return voice_notes.normalise_spoken_keyword(transcript.text), ""


@router.post("/api/channels/webhook/telegram")
async def inbound_telegram_webhook(
    request: Request, session: AsyncSession = Depends(get_session)
) -> Any:
    """POST /api/channels/webhook/telegram — secret-token authenticated updates."""
    adapter = get_channel_adapter("telegram", "telegram")
    try:
        valid = await adapter.verify_webhook(request)
    except ChannelNotConfiguredError as exc:
        return _error(409, "NOT_CONFIGURED", str(exc))
    except ChannelAdapterError as exc:  # pragma: no cover - defensive
        return _error(400, "CHANNEL_ERROR", str(exc))
    if not valid:
        return _error(
            403,
            "TELEGRAM_SECRET_INVALID",
            "The webhook secret header does not match the configured secret.",
        )

    raw = await request.body()
    try:
        payload = json.loads(raw or b"{}")
    except ValueError:
        return _error(400, "TELEGRAM_PAYLOAD_INVALID", "The update is not JSON.")
    if not isinstance(payload, dict):
        return _error(400, "TELEGRAM_PAYLOAD_INVALID", "The update is not an object.")

    if not adapter.is_message_update(payload):
        # Acknowledged, not processed: a 4xx would be retried until Telegram gives up.
        return {"ok": True, "ignored": "unsupported_update"}

    try:
        event = adapter.parse_inbound(payload)
    except ValueError as exc:
        return _error(422, "TELEGRAM_UPDATE_INVALID", str(exc))

    tenant_id = await _telegram_tenant_id(session)
    if tenant_id is not None:
        existing = await session.scalar(
            select(MessageWebhookReceipt).where(
                MessageWebhookReceipt.channel == "telegram",
                MessageWebhookReceipt.provider_message_id == event.provider_message_id,
            )
        )
        if existing is not None:
            return {"ok": True, "duplicate": True, "provider_message_id": event.provider_message_id}
        session.add(
            MessageWebhookReceipt(
                tenant_id=tenant_id,
                channel="telegram",
                provider_message_id=event.provider_message_id,
            )
        )

    body = event.body
    problem = ""
    if event.voice_note_file_id:
        api_key = (settings.voice_note_stt_api_key or settings.deepgram_api_key or "").strip()
        if api_key:
            spoken, problem = await _transcribe_telegram_voice(adapter, event, api_key=api_key)
            body = spoken or body
        else:
            problem = "voice_note_stt_not_configured"

    disposition, reply = classify_compliance_keyword(body)
    if problem == "voice_note_stt_not_configured":
        reply = "Voice messages are not enabled on this bot yet. Please send text."
    elif problem in ("voice_note_unreadable", "voice_note_silent"):
        reply = "We could not read that voice message. Please send it as text."

    replied = False
    if reply and adapter.configured():
        try:
            await adapter.send_message(to_number=event.from_address.split(":", 1)[-1], body=reply)
            replied = True
        except (ChannelDeliveryError, ChannelNotConfiguredError):
            replied = False

    await session.commit()
    return {
        "ok": True,
        "duplicate": False,
        "provider_message_id": event.provider_message_id,
        "keyword": disposition.value,
        # Stated, not hidden: see the module docstring.
        "dnc_applied": False,
        "dnc_reason": "telegram_has_no_e164_identity",
        "transcribed": bool(body and event.voice_note_file_id and not problem),
        "voice_note_problem": problem,
        "replied": replied,
    }


# --------------------------------------------------------------------------- #
# Messenger (F8)
# --------------------------------------------------------------------------- #

@router.get("/api/channels/webhook/messenger", response_class=PlainTextResponse)
async def verify_messenger_webhook(
    mode: str = Query(default="", alias="hub.mode"),
    token: str = Query(default="", alias="hub.verify_token"),
    challenge: str = Query(default="", alias="hub.challenge"),
) -> Any:
    """The Meta subscription handshake, echoed as plain text."""
    expected = (settings.messenger_verify_token or "").strip()
    if not expected:
        return _error(
            409,
            "MESSENGER_VERIFY_TOKEN_NOT_CONFIGURED",
            "The Messenger verify token is not configured, so the webhook cannot be subscribed.",
        )
    if (mode or "").strip() != "subscribe":
        return _error(403, "MESSENGER_VERIFY_MODE_INVALID", "hub.mode must be 'subscribe'.")
    if not hmac.compare_digest((token or "").strip(), expected):
        return _error(
            403, "MESSENGER_VERIFY_TOKEN_INVALID", "hub.verify_token does not match."
        )
    if not (challenge or "").strip():
        return _error(403, "MESSENGER_VERIFY_CHALLENGE_MISSING", "hub.challenge is missing.")
    return PlainTextResponse(challenge)


async def _messenger_tenant_id(session: AsyncSession) -> Any:
    row = await session.scalar(
        select(MessageChannel)
        .where(
            MessageChannel.channel_type == "messenger",
            MessageChannel.provider == "messenger",
            MessageChannel.is_active.is_(True),
        )
        .order_by(MessageChannel.created_at.asc())
    )
    return row.tenant_id if row is not None else None


@router.post("/api/channels/webhook/messenger")
async def inbound_messenger_webhook(
    request: Request, session: AsyncSession = Depends(get_session)
) -> Any:
    """POST /api/channels/webhook/messenger — Meta-signed page events."""
    adapter = get_channel_adapter("messenger", "messenger")
    raw = await request.body()
    try:
        valid = await adapter.verify_webhook(request, raw_body=raw)
    except ChannelNotConfiguredError as exc:
        return _error(409, "NOT_CONFIGURED", str(exc))
    except ChannelAdapterError as exc:  # pragma: no cover - defensive
        return _error(400, "CHANNEL_ERROR", str(exc))
    if not valid:
        return _error(
            403,
            "MESSENGER_SIGNATURE_INVALID",
            "The X-Hub-Signature-256 header does not match the body.",
        )

    try:
        payload = json.loads(raw or b"{}")
    except ValueError:
        return _error(400, "MESSENGER_PAYLOAD_INVALID", "The event is not JSON.")
    if not isinstance(payload, dict):
        return _error(400, "MESSENGER_PAYLOAD_INVALID", "The event is not an object.")

    if not adapter.is_page_event(payload):
        # `object` is `instagram`/`whatsapp_business_account` on some subscriptions.
        return {"ok": True, "ignored": "not_a_page_event"}

    try:
        event = adapter.parse_inbound(payload)
    except ValueError:
        # delivery/read/postback-only events carry no message; acknowledged, not refused.
        return {"ok": True, "ignored": "no_message_event"}

    tenant_id = await _messenger_tenant_id(session)
    if tenant_id is not None:
        existing = await session.scalar(
            select(MessageWebhookReceipt).where(
                MessageWebhookReceipt.channel == "messenger",
                MessageWebhookReceipt.provider_message_id == event.provider_message_id,
            )
        )
        if existing is not None:
            return {"ok": True, "duplicate": True, "provider_message_id": event.provider_message_id}
        session.add(
            MessageWebhookReceipt(
                tenant_id=tenant_id,
                channel="messenger",
                provider_message_id=event.provider_message_id,
            )
        )

    body = event.body
    problem = ""
    if event.voice_note_url:
        api_key = (settings.voice_note_stt_api_key or settings.deepgram_api_key or "").strip()
        allowed = media_hosts_from_config(settings.messenger_media_hosts)
        if not api_key:
            problem = "voice_note_stt_not_configured"
        elif not allowed:
            problem = "messenger_media_host_unverified"
        else:
            try:
                audio, served = await voice_notes.download_meta_attachment(
                    event.voice_note_url, allowed_hosts=allowed
                )
                transcript = await voice_notes.transcribe(
                    audio,
                    content_type=served,
                    api_key=api_key,
                    model=settings.voice_note_stt_model,
                    language=settings.voice_note_language,
                )
                body = voice_notes.normalise_spoken_keyword(transcript.text) or body
                problem = "" if transcript.text else "voice_note_silent"
            except voice_notes.VoiceNoteError as exc:
                problem = exc.code.lower()

    disposition, reply = classify_compliance_keyword(body)
    if problem == "voice_note_stt_not_configured":
        reply = "Voice messages are not enabled on this Page yet. Please send text."
    elif problem == "messenger_media_host_unverified":
        reply = "We could not read that voice message. Please send it as text."
    elif problem and problem.startswith("voice_note"):
        reply = "We could not read that voice message. Please send it as text."

    replied = False
    if reply and adapter.configured():
        try:
            await adapter.send_message(
                to_number=event.from_address.split(":", 1)[-1], body=reply
            )
            replied = True
        except (ChannelDeliveryError, ChannelNotConfiguredError):
            replied = False

    await session.commit()
    return {
        "ok": True,
        "duplicate": False,
        "provider_message_id": event.provider_message_id,
        "keyword": disposition.value,
        "dnc_applied": False,
        "dnc_reason": "messenger_has_no_e164_identity",
        "voice_note_problem": problem,
        "replied": replied,
    }
