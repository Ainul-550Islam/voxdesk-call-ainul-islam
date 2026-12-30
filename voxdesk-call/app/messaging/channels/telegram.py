"""Telegram Bot API channel adapter (F7).

One credential — `bot_token` — and one authenticator: an `X-Telegram-Bot-Api-Secret-Token`
header that Telegram echoes from the `secret_token` given to `setWebhook`. Telegram
does **not** sign request bodies, so that header is the whole proof, and it is
compared in constant time. With no secret configured the adapter refuses instead of
accepting anonymous updates: a public URL that anybody can POST to is not a webhook.

Three shapes differ from the SMS/WhatsApp adapters and are worth stating:

* A Telegram chat has no phone number. `from_address` is `telegram:<chat_id>`, and
  `from_e164` is empty rather than a fabricated number.
* Audio arrives as a `file_id`, not a URL. `getFile` turns it into a short-lived
  path (`https://api.telegram.org/file/bot<token>/<file_path>`, valid about an hour,
  20 MB cap) and only then can it be downloaded.
* Telegram retries a non-2xx, so duplicate `update_id`s are normal traffic and the
  caller must de-duplicate.

Limits are Telegram's, not invented here: 1–4096 characters of text, `sendVoice`
up to 50 MB of OGG/OPUS, `getFile` downloads up to 20 MB.
"""

from __future__ import annotations

import hmac
from typing import Any, Callable, Mapping

from fastapi import Request

from app.core.config import settings
from app.messaging.channels.base import (
    ChannelAdapter,
    ChannelDeliveryError,
    ChannelNotConfiguredError,
    classify_compliance_keyword,
)
from app.schemas.messaging import InboundMessageEvent, OutboundMessageResult

BOT_API_BASE = "https://api.telegram.org"
#: `getFile` refuses to prepare anything larger, so a bigger attachment cannot be
#: transcribed no matter how patient the caller is.
TELEGRAM_MAX_DOWNLOAD_BYTES = 20 * 1024 * 1024
#: Telegram's own ceiling for a forwarded voice message.
TELEGRAM_MAX_VOICE_BYTES = 50 * 1024 * 1024
TELEGRAM_MAX_TEXT = 4096
TELEGRAM_MAX_CAPTION = 1024

#: The update kinds this channel understands. Anything else is acknowledged and
#: ignored — `callback_query`, `edited_message`, and every future update type.
MESSAGE_UPDATE_KEYS = ("message",)


def telegram_secret_matches(header_value: str, expected: str) -> bool:
    """Constant-time comparison of the secret header. Empty expected never matches."""
    if not (expected or "").strip():
        return False
    return hmac.compare_digest((header_value or "").strip(), expected.strip())


class TelegramAdapter(ChannelAdapter):
    """Telegram Bot API messaging adapter."""

    provider = "telegram"
    channel_type = "telegram"
    supports_templates = False
    supports_media = True
    webhook_signature_scheme = "telegram-secret-token"

    def __init__(self, *, transport: Callable[..., Any] | None = None) -> None:
        self._transport = transport

    # -- configuration -----------------------------------------------------

    def _resolve_creds(
        self, channel_config: Mapping[str, Any] | None = None
    ) -> tuple[str, str]:
        cfg = dict(channel_config or {})
        token = str(cfg.get("bot_token") or settings.telegram_bot_token or "").strip()
        secret = str(
            cfg.get("webhook_secret") or settings.telegram_webhook_secret or ""
        ).strip()
        return token, secret

    def missing_credentials(self, channel_config: Mapping[str, Any] | None = None) -> list[str]:
        token, secret = self._resolve_creds(channel_config)
        missing: list[str] = []
        if not token:
            missing.append("TELEGRAM_BOT_TOKEN")
        if not secret:
            missing.append("TELEGRAM_WEBHOOK_SECRET")
        return missing

    def _url(self, method: str, token: str) -> str:
        return f"{BOT_API_BASE}/bot{token}/{method}"

    async def _call(
        self, method: str, token: str, payload: Mapping[str, Any]
    ) -> dict[str, Any]:
        url = self._url(method, token)
        if self._transport is not None:
            status_code, body = await self._transport("POST", url, json=dict(payload))
        else:
            import httpx

            async with httpx.AsyncClient(timeout=15.0) as client:
                response = await client.post(url, json=dict(payload))
            status_code = response.status_code
            try:
                body = response.json()
            except ValueError:
                body = {}
        if status_code >= 400:
            raise ChannelDeliveryError(
                f"Telegram {method} failed with HTTP {status_code}"
            )
        if isinstance(body, Mapping) and body.get("ok") is False:
            description = str(body.get("description") or "unknown error")
            raise ChannelDeliveryError(f"Telegram {method} refused: {description}")
        return dict(body) if isinstance(body, Mapping) else {}

    # -- outbound ----------------------------------------------------------

    async def send_message(
        self,
        *,
        to_number: str,
        from_number: str | None = None,
        body: str,
        media_urls: list[str] | None = None,
        template_sid: str | None = None,
        template_variables: Mapping[str, Any] | None = None,
        metadata: Mapping[str, Any] | None = None,
        channel_config: Mapping[str, Any] | None = None,
    ) -> OutboundMessageResult:
        del from_number, media_urls, template_sid, template_variables, metadata
        self.require_configured(channel_config)
        token, _ = self._resolve_creds(channel_config)
        chat_id = str(to_number or "").strip()
        if not chat_id:
            raise ChannelDeliveryError("A Telegram chat id is required.")
        text = (body or "").strip()
        if not text:
            raise ChannelDeliveryError("A Telegram message cannot be empty.")
        if len(text) > TELEGRAM_MAX_TEXT:
            raise ChannelDeliveryError(
                f"Telegram text is limited to {TELEGRAM_MAX_TEXT} characters."
            )
        result = await self._call(
            "sendMessage", token, {"chat_id": chat_id, "text": text}
        )
        message = result.get("result") if isinstance(result.get("result"), Mapping) else {}
        message_id = str(message.get("message_id") or "").strip()
        if not message_id:
            raise ChannelDeliveryError("Telegram returned no message_id.")
        return OutboundMessageResult(
            provider=self.provider,
            channel_type=self.channel_type,
            provider_message_id=message_id,
            status="sent",
            to_address=f"telegram:{chat_id}",
            from_address="telegram:bot",
            raw_status="ok",
        )

    async def send_voice(
        self,
        *,
        to_number: str,
        voice: str,
        caption: str = "",
        channel_config: Mapping[str, Any] | None = None,
    ) -> OutboundMessageResult:
        """Send a voice message by `file_id`, or by an https URL Telegram fetches.

        `voice` is passed through untranslated: Telegram accepts a `file_id` it
        already knows (no upload, no limit) or a URL it can fetch itself.
        """
        self.require_configured(channel_config)
        token, _ = self._resolve_creds(channel_config)
        chat_id = str(to_number or "").strip()
        if not chat_id or not (voice or "").strip():
            raise ChannelDeliveryError("A Telegram voice message needs a chat id and a voice.")
        if len(caption) > TELEGRAM_MAX_CAPTION:
            raise ChannelDeliveryError(
                f"Telegram captions are limited to {TELEGRAM_MAX_CAPTION} characters."
            )
        payload: dict[str, Any] = {"chat_id": chat_id, "voice": voice.strip()}
        if caption:
            payload["caption"] = caption
        result = await self._call("sendVoice", token, payload)
        message = result.get("result") if isinstance(result.get("result"), Mapping) else {}
        message_id = str(message.get("message_id") or "").strip()
        if not message_id:
            raise ChannelDeliveryError("Telegram returned no message_id for the voice message.")
        return OutboundMessageResult(
            provider=self.provider,
            channel_type=self.channel_type,
            provider_message_id=message_id,
            status="sent",
            to_address=f"telegram:{chat_id}",
            from_address="telegram:bot",
            raw_status="ok",
        )

    async def get_file(
        self, file_id: str, *, channel_config: Mapping[str, Any] | None = None
    ) -> str:
        """`getFile` → an absolute download URL. Raises when Telegram has no such file."""
        self.require_configured(channel_config)
        token, _ = self._resolve_creds(channel_config)
        cleaned = (file_id or "").strip()
        if not cleaned:
            raise ChannelDeliveryError("A Telegram file_id is required.")
        result = await self._call("getFile", token, {"file_id": cleaned})
        file_obj = result.get("result") if isinstance(result.get("result"), Mapping) else {}
        path = str(file_obj.get("file_path") or "").strip()
        if not path:
            raise ChannelDeliveryError("Telegram getFile returned no file_path.")
        size = file_obj.get("file_size")
        if isinstance(size, int) and size > TELEGRAM_MAX_DOWNLOAD_BYTES:
            raise ChannelDeliveryError(
                f"The Telegram file is larger than {TELEGRAM_MAX_DOWNLOAD_BYTES} bytes."
            )
        return f"{BOT_API_BASE}/file/bot{token}/{path}"

    # -- inbound -----------------------------------------------------------

    async def verify_webhook(
        self,
        request: Request,
        *,
        raw_body: bytes | None = None,
        channel_config: Mapping[str, Any] | None = None,
    ) -> bool:
        """The secret-token header is the only proof; Telegram signs nothing."""
        del raw_body
        _, secret = self._resolve_creds(channel_config)
        if not secret:
            raise ChannelNotConfiguredError(
                "TELEGRAM_WEBHOOK_SECRET is NOT_CONFIGURED; a public Telegram webhook "
                "cannot be authenticated without it.",
                provider=self.provider,
                channel_type=self.channel_type,
                missing=["TELEGRAM_WEBHOOK_SECRET"],
            )
        header = str(request.headers.get("X-Telegram-Bot-Api-Secret-Token") or "")
        return telegram_secret_matches(header, secret)

    @staticmethod
    def is_message_update(payload: Mapping[str, Any]) -> bool:
        return any(isinstance(payload.get(key), Mapping) for key in MESSAGE_UPDATE_KEYS)

    def parse_inbound(self, payload: Mapping[str, Any]) -> InboundMessageEvent:
        message = payload.get("message")
        if not isinstance(message, Mapping):
            raise ValueError("Telegram update carries no message.")
        update_id = str(payload.get("update_id") or "").strip()
        message_id = str(message.get("message_id") or "").strip()
        if not message_id:
            raise ValueError("Telegram message has no message_id.")
        chat = message.get("chat") if isinstance(message.get("chat"), Mapping) else {}
        chat_id = str(chat.get("id") or "").strip()
        if not chat_id:
            raise ValueError("Telegram message has no chat id.")
        body = str(message.get("text") or message.get("caption") or "")
        voice_id, voice_type = _audio_attachment(message)
        keyword, _ = classify_compliance_keyword(body)
        return InboundMessageEvent(
            provider=self.provider,
            channel_type=self.channel_type,
            provider_message_id=f"tg:{update_id or message_id}",
            from_address=f"telegram:{chat_id}",
            to_address="telegram:bot",
            # No phone number exists on this channel; empty is honest, inventing
            # one would poison the DNC list with a number nobody owns.
            from_e164="",
            to_e164="",
            body=body,
            media_urls=[],
            media_content_types=[voice_type] if voice_type else [],
            voice_note_url=None,
            voice_note_content_type=voice_type or None,
            voice_note_file_id=voice_id or None,
            keyword=keyword,
        )


def _audio_attachment(message: Mapping[str, Any]) -> tuple[str, str]:
    """The first audio attachment: `voice` (a real voice note), then `audio`."""
    for key, default_type in (("voice", "audio/ogg"), ("audio", "audio/mpeg")):
        node = message.get(key)
        if isinstance(node, Mapping):
            file_id = str(node.get("file_id") or "").strip()
            if file_id:
                # `voice` is OGG/OPUS by definition; `audio` states its own type.
                mime = str(node.get("mime_type") or "").strip() or default_type
                return file_id, mime
    document = message.get("document")
    if isinstance(document, Mapping):
        mime = str(document.get("mime_type") or "").strip()
        file_id = str(document.get("file_id") or "").strip()
        if file_id and mime.startswith("audio/"):
            return file_id, mime
    return "", ""
