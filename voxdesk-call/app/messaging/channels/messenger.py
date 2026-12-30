"""Messenger Platform channel adapter (F8).

Same envelope as every Meta product, different product: `object: "page"`, entries
carrying a `messaging[]` array, and events keyed by **PSID** (page-scoped user id)
rather than by a phone number or a chat id.

Authentication is `X-Hub-Signature-256`, the HMAC of the raw body keyed with the
app secret — the *same* primitive WhatsApp Cloud calling uses, which is why it now
lives in `app/core/webhook_signature.py` and this module only supplies its own
error codes. The `GET` handshake is the Meta-standard `hub.mode` /
`hub.verify_token` / `hub.challenge` echo.

Two Messenger-specific facts the code has to respect:

* **The 24-hour window.** Send API calls carry `messaging_type=RESPONSE` for a
  reply inside the window; there is no way to *make* a cold conversation warm by
  setting a field, so nothing here pretends otherwise.
* **Audio attachments arrive as a URL Meta hosts.** That URL is not on a host this
  repository has verified, so it is never fetched blindly: the download allowlist is
  operator configuration (`MESSENGER_MEDIA_HOSTS`), and with it empty the route
  reports `messenger_media_host_unverified` instead of making an SSRF out of a
  webhook body.
"""

from __future__ import annotations

from typing import Any, Callable, Mapping

from fastapi import Request

from app.core import webhook_signature
from app.core.config import settings
from app.messaging.channels.base import (
    ChannelAdapter,
    ChannelDeliveryError,
    ChannelNotConfiguredError,
    classify_compliance_keyword,
)
from app.schemas.messaging import InboundMessageEvent, OutboundMessageResult

#: Messenger text is limited to 2000 UTF-8 characters.
MESSENGER_MAX_TEXT = 2000
#: Send API attachment ceiling.
MESSENGER_MAX_ATTACHMENT_BYTES = 25 * 1024 * 1024
#: Attachment types Meta documents for inbound messages.
MESSENGER_ATTACHMENT_TYPES = ("image", "audio", "video", "file", "reel", "ig_reel")


def media_hosts_from_config(value: str) -> tuple[str, ...]:
    """Parse the operator's comma-separated host allowlist. Empty means "nothing"."""
    return tuple(part.strip().lower() for part in (value or "").split(",") if part.strip())


class MessengerAdapter(ChannelAdapter):
    """Messenger Platform (Facebook Page) messaging adapter."""

    provider = "messenger"
    channel_type = "messenger"
    supports_templates = True
    supports_media = True
    webhook_signature_scheme = "meta-x-hub-signature-256"

    def __init__(
        self,
        *,
        transport: Callable[..., Any] | None = None,
        graph_version: str = "v27.0",
        graph_base_url: str = "https://graph.facebook.com",
    ) -> None:
        self._transport = transport
        self._graph_version = graph_version
        self._graph_base_url = graph_base_url.rstrip("/")

    # -- configuration -----------------------------------------------------

    def _resolve_creds(
        self, channel_config: Mapping[str, Any] | None = None
    ) -> tuple[str, str, str]:
        cfg = dict(channel_config or {})
        token = str(cfg.get("page_token") or settings.messenger_page_token or "").strip()
        secret = str(cfg.get("app_secret") or settings.messenger_app_secret or "").strip()
        verify = str(
            cfg.get("verify_token") or settings.messenger_verify_token or ""
        ).strip()
        return token, secret, verify

    def missing_credentials(self, channel_config: Mapping[str, Any] | None = None) -> list[str]:
        token, secret, verify = self._resolve_creds(channel_config)
        missing: list[str] = []
        if not token:
            missing.append("MESSENGER_PAGE_TOKEN")
        if not secret:
            missing.append("MESSENGER_APP_SECRET")
        if not verify:
            missing.append("MESSENGER_VERIFY_TOKEN")
        return missing

    @property
    def messages_url(self) -> str:
        return f"{self._graph_base_url}/{self._graph_version}/me/messages"

    # -- outbound ----------------------------------------------------------

    async def _send(self, token: str, payload: Mapping[str, Any]) -> str:
        url = f"{self.messages_url}?access_token={token}"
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
            raise ChannelDeliveryError(f"Messenger Send API failed with HTTP {status_code}")
        message_id = ""
        if isinstance(body, Mapping):
            message_id = str(body.get("message_id") or "").strip()
        if not message_id:
            raise ChannelDeliveryError("Messenger Send API returned no message_id.")
        return message_id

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
        del from_number, template_sid, template_variables, metadata
        self.require_configured(channel_config)
        token, _, _ = self._resolve_creds(channel_config)
        psid = str(to_number or "").strip()
        if not psid:
            raise ChannelDeliveryError("A Messenger PSID is required.")
        text = (body or "").strip()
        # An attachment-only message is legal; empty with no attachment is not.
        if not text and not media_urls:
            raise ChannelDeliveryError("A Messenger message cannot be empty.")
        if len(text) > MESSENGER_MAX_TEXT:
            raise ChannelDeliveryError(
                f"Messenger text is limited to {MESSENGER_MAX_TEXT} characters."
            )
        payload: dict[str, Any] = {
            "recipient": {"id": psid},
            # RESPONSE is the only type honest for a reply inside the 24-hour
            # window; nothing here can widen that window.
            "messaging_type": "RESPONSE",
            "message": {"text": text},
        }
        if media_urls:
            payload["message"] = {
                "attachment": {
                    "type": "audio",
                    "payload": {"url": str(media_urls[0]), "is_reusable": False},
                }
            }
        message_id = await self._send(token, payload)
        return OutboundMessageResult(
            provider=self.provider,
            channel_type=self.channel_type,
            provider_message_id=message_id,
            status="sent",
            to_address=f"messenger:{psid}",
            from_address="messenger:page",
            raw_status="ok",
        )

    async def send_audio(
        self,
        *,
        to_number: str,
        audio_url: str,
        channel_config: Mapping[str, Any] | None = None,
    ) -> OutboundMessageResult:
        """Send audio by URL. Meta fetches it, so it must be publicly reachable."""
        if not (audio_url or "").strip().lower().startswith("https://"):
            raise ChannelDeliveryError("A Messenger audio attachment must be an https URL.")
        return await self.send_message(
            to_number=to_number,
            body=" ",
            media_urls=[audio_url.strip()],
            channel_config=channel_config,
        )

    # -- inbound -----------------------------------------------------------

    async def verify_webhook(
        self,
        request: Request,
        *,
        raw_body: bytes | None = None,
        channel_config: Mapping[str, Any] | None = None,
    ) -> bool:
        """`X-Hub-Signature-256` over the raw body, exactly as Meta computes it."""
        _, secret, _ = self._resolve_creds(channel_config)
        body = raw_body if raw_body is not None else await request.body()
        header = str(request.headers.get("X-Hub-Signature-256") or "")
        try:
            webhook_signature.verify_hmac_sha256(
                body,
                header,
                secret,
                unconfigured_code="MESSENGER_APP_SECRET_NOT_CONFIGURED",
                missing_code="MESSENGER_SIGNATURE_MISSING",
                malformed_code="MESSENGER_SIGNATURE_MALFORMED",
                invalid_code="MESSENGER_SIGNATURE_INVALID",
            )
        except webhook_signature.WebhookSignatureError as exc:
            if exc.status_code == 503:
                raise ChannelNotConfiguredError(
                    exc.message,
                    provider=self.provider,
                    channel_type=self.channel_type,
                    missing=["MESSENGER_APP_SECRET"],
                ) from None
            return False
        return True

    @staticmethod
    def is_page_event(payload: Mapping[str, Any]) -> bool:
        return str(payload.get("object") or "").strip() == "page"

    def parse_inbound(self, payload: Mapping[str, Any]) -> InboundMessageEvent:
        if not self.is_page_event(payload):
            raise ValueError("Messenger payload is not a page event.")
        messaging = _first_messaging(payload)
        if messaging is None:
            raise ValueError("Messenger event carries no messaging entry.")
        sender = messaging.get("sender") if isinstance(messaging.get("sender"), Mapping) else {}
        psid = str(sender.get("id") or "").strip()
        if not psid:
            raise ValueError("Messenger event has no sender PSID.")
        message = messaging.get("message") if isinstance(messaging.get("message"), Mapping) else {}
        mid = str(message.get("mid") or "").strip()
        if not mid:
            raise ValueError("Messenger event has no message id (mid).")
        text = str(message.get("text") or "")
        audio_url, audio_type = _audio_attachment(message)
        keyword, _ = classify_compliance_keyword(text)
        return InboundMessageEvent(
            provider=self.provider,
            channel_type=self.channel_type,
            provider_message_id=f"msgr:{mid}",
            from_address=f"messenger:{psid}",
            to_address="messenger:page",
            # No phone number exists on this channel.
            from_e164="",
            to_e164="",
            body=text,
            media_urls=[audio_url] if audio_url else [],
            media_content_types=[audio_type] if audio_type else [],
            voice_note_url=audio_url or None,
            voice_note_content_type=audio_type or None,
            keyword=keyword,
        )


def _first_messaging(payload: Mapping[str, Any]) -> Mapping[str, Any] | None:
    entries = payload.get("entry")
    if not isinstance(entries, list):
        return None
    for entry in entries:
        if not isinstance(entry, Mapping):
            continue
        events = entry.get("messaging")
        if isinstance(events, list):
            for event in events:
                if isinstance(event, Mapping) and (
                    isinstance(event.get("message"), Mapping)
                    or isinstance(event.get("postback"), Mapping)
                ):
                    return event
    return None


def _audio_attachment(message: Mapping[str, Any]) -> tuple[str, str]:
    """The first audio attachment's URL. Messenger states `payload.url`."""
    attachments = message.get("attachments")
    if not isinstance(attachments, list):
        return "", ""
    for attachment in attachments:
        if not isinstance(attachment, Mapping):
            continue
        kind = str(attachment.get("type") or "").strip().lower()
        if kind != "audio":
            continue
        payload = attachment.get("payload")
        if isinstance(payload, Mapping):
            url = str(payload.get("url") or "").strip()
            if url:
                return url, "audio/mpeg"
    return "", ""
