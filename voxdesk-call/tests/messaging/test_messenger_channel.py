"""F8: the Messenger channel — a signed Meta webhook, and an attachment never fetched blind.

Messenger is the third Meta product in this repository and the second to sign with
`X-Hub-Signature-256`. That HMAC now lives in `app/core/webhook_signature.py`, and
the tests that matter are the ones that would pass for a broken verifier:

* a signature computed over re-serialised JSON is **not** the signature of the
  bytes, so it is refused;
* an unset app secret answers 409 rather than trusting an unsigned page event;
* a body swapped after signing is refused, and nothing is written.

The Messenger-specific decisions are tested too: a delivery/read receipt carries no
message and must be acknowledged (Meta retries), `messaging_type` is `RESPONSE`
because nothing here can widen the 24-hour window, and an audio attachment's URL is
**not** fetched unless the operator has allowlisted its host — the refusal names
`MESSENGER_MEDIA_HOST_UNVERIFIED` rather than making an SSRF out of a webhook body.
"""

from __future__ import annotations

import hashlib
import hmac
import json

import pytest
from httpx import AsyncClient
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core import webhook_signature
from app.core.config import settings
from app.db.models import MessageWebhookReceipt
from app.messaging import voice_notes
from app.messaging.channels import get_channel_adapter
from app.messaging.channels.base import ChannelDeliveryError, ChannelNotConfiguredError
from app.messaging.channels.messenger import (
    MESSENGER_MAX_TEXT,
    MessengerAdapter,
    media_hosts_from_config,
)

APP_SECRET = "msgr_app_secret_7c1f"
PAGE_TOKEN = "EAAG-page-token"
VERIFY_TOKEN = "msgr_verify_2b9e"
PSID = "1254459154682919"
MID = "mid.1457764197618:41d102a3e1ae206a38"


def page_event(**message: object) -> dict:
    node = {"mid": MID, "text": "hello"}
    node.update(message)
    return {
        "object": "page",
        "entry": [
            {
                "id": "102290129340398",
                "time": 1749197480000,
                "messaging": [
                    {
                        "sender": {"id": PSID},
                        "recipient": {"id": "102290129340398"},
                        "timestamp": 1749197480000,
                        "message": node,
                    }
                ],
            }
        ],
    }


def audio_event(url: str = "https://cdn.example/voice/a.mp4") -> dict:
    return page_event(
        text=None,
        attachments=[{"type": "audio", "payload": {"url": url}}],
    )


def sign(body: bytes, secret: str = APP_SECRET) -> str:
    return "sha256=" + hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()


async def post(client, payload: dict, *, signature: str | None = None, raw: bytes | None = None):
    body = raw if raw is not None else json.dumps(payload).encode()
    headers = {"content-type": "application/json"}
    headers["X-Hub-Signature-256"] = sign(body) if signature is None else signature
    return await client.post("/api/channels/webhook/messenger", content=body, headers=headers)


@pytest.fixture
def messenger_env(monkeypatch):
    monkeypatch.setattr(settings, "messenger_page_token", PAGE_TOKEN)
    monkeypatch.setattr(settings, "messenger_app_secret", APP_SECRET)
    monkeypatch.setattr(settings, "messenger_verify_token", VERIFY_TOKEN)
    monkeypatch.setattr(settings, "messenger_media_hosts", "")
    monkeypatch.setattr(settings, "deepgram_api_key", "dg-key")
    monkeypatch.setattr(settings, "voice_note_stt_api_key", "")
    return APP_SECRET


async def register_channel(client, owner_a) -> None:
    from tests.conftest import auth_headers

    created = await client.post(
        "/api/channels",
        headers=await auth_headers(client, owner_a),
        json={
            "channel_type": "messenger",
            "provider": "messenger",
            "config": {"page_token": PAGE_TOKEN},
            "is_active": True,
        },
    )
    assert created.status_code == 201, created.text


# --------------------------------------------------------------------------- #
# the handshake
# --------------------------------------------------------------------------- #

async def test_the_hub_challenge_is_echoed_as_plain_text(client: AsyncClient, messenger_env) -> None:
    resp = await client.get(
        "/api/channels/webhook/messenger",
        params={"hub.mode": "subscribe", "hub.verify_token": VERIFY_TOKEN, "hub.challenge": "42"},
    )
    assert resp.status_code == 200
    assert resp.text == "42"
    assert resp.headers["content-type"].startswith("text/plain")


@pytest.mark.parametrize(
    "params, code",
    [
        ({"hub.mode": "subscribe", "hub.verify_token": "wrong", "hub.challenge": "1"}, "MESSENGER_VERIFY_TOKEN_INVALID"),
        ({"hub.mode": "nope", "hub.verify_token": VERIFY_TOKEN, "hub.challenge": "1"}, "MESSENGER_VERIFY_MODE_INVALID"),
        ({"hub.mode": "subscribe", "hub.verify_token": VERIFY_TOKEN}, "MESSENGER_VERIFY_CHALLENGE_MISSING"),
    ],
)
async def test_a_bad_handshake_is_refused(client: AsyncClient, messenger_env, params, code) -> None:
    resp = await client.get("/api/channels/webhook/messenger", params=params)
    assert resp.status_code == 403
    assert resp.json()["detail"]["code"] == code


async def test_an_unconfigured_verify_token_refuses(client: AsyncClient, messenger_env, monkeypatch) -> None:
    monkeypatch.setattr(settings, "messenger_verify_token", "")
    resp = await client.get(
        "/api/channels/webhook/messenger",
        params={"hub.mode": "subscribe", "hub.verify_token": "", "hub.challenge": "1"},
    )
    assert resp.status_code == 409
    assert resp.json()["detail"]["code"] == "MESSENGER_VERIFY_TOKEN_NOT_CONFIGURED"


# --------------------------------------------------------------------------- #
# the signature
# --------------------------------------------------------------------------- #

def test_the_shared_primitive_signs_bytes_not_reserialised_json() -> None:
    raw = b'{"object":"page",  "entry": []}'
    webhook_signature.verify_hmac_sha256(raw, sign(raw), APP_SECRET)      # bytes pass
    reserialised = json.dumps(json.loads(raw)).encode()
    with pytest.raises(webhook_signature.WebhookSignatureError) as exc:
        webhook_signature.verify_hmac_sha256(raw, sign(reserialised), APP_SECRET)
    assert exc.value.code == "WEBHOOK_SIGNATURE_INVALID"


async def test_an_unset_app_secret_refuses_instead_of_trusting(
    client: AsyncClient, db: AsyncSession, messenger_env, monkeypatch
) -> None:
    monkeypatch.setattr(settings, "messenger_app_secret", "")
    resp = await post(client, page_event())
    assert resp.status_code == 409
    assert resp.json()["detail"]["code"] == "NOT_CONFIGURED"
    assert await db.scalar(select(func.count()).select_from(MessageWebhookReceipt)) == 0


@pytest.mark.parametrize("signature", ["", "sha256=nothex", "sha1=" + "a" * 40])
async def test_a_missing_or_malformed_signature_is_refused(
    client: AsyncClient, db: AsyncSession, messenger_env, signature
) -> None:
    resp = await post(client, page_event(), signature=signature)
    assert resp.status_code == 403
    assert await db.scalar(select(func.count()).select_from(MessageWebhookReceipt)) == 0


async def test_a_body_swapped_after_signing_is_refused(
    client: AsyncClient, db: AsyncSession, messenger_env
) -> None:
    signed = json.dumps(page_event()).encode()
    tampered = json.dumps(page_event(text="attacker")).encode()
    resp = await client.post(
        "/api/channels/webhook/messenger",
        content=tampered,
        headers={"content-type": "application/json", "X-Hub-Signature-256": sign(signed)},
    )
    assert resp.status_code == 403
    assert resp.json()["detail"]["code"] == "MESSENGER_SIGNATURE_INVALID"
    assert await db.scalar(select(func.count()).select_from(MessageWebhookReceipt)) == 0


# --------------------------------------------------------------------------- #
# the adapter
# --------------------------------------------------------------------------- #

def test_the_adapter_is_registered_and_needs_three_things() -> None:
    adapter = get_channel_adapter("messenger", "messenger")
    assert isinstance(adapter, MessengerAdapter)
    assert adapter.missing_credentials() == [
        "MESSENGER_PAGE_TOKEN",
        "MESSENGER_APP_SECRET",
        "MESSENGER_VERIFY_TOKEN",
    ]


def test_a_text_message_parses_without_a_phone_number() -> None:
    event = MessengerAdapter().parse_inbound(page_event())
    assert event.provider_message_id == f"msgr:{MID}"
    assert event.from_address == f"messenger:{PSID}"
    assert event.body == "hello"
    assert event.from_e164 == ""
    assert event.voice_note_url is None


def test_an_audio_attachment_is_recognised_by_type() -> None:
    event = MessengerAdapter().parse_inbound(audio_event("https://cdn.example/a.mp4"))
    assert event.voice_note_url == "https://cdn.example/a.mp4"
    assert event.media_content_types == ["audio/mpeg"]


def test_an_image_attachment_is_not_audio() -> None:
    payload = page_event(
        text=None, attachments=[{"type": "image", "payload": {"url": "https://cdn.example/a.jpg"}}]
    )
    assert MessengerAdapter().parse_inbound(payload).voice_note_url is None


def test_a_payload_that_is_not_a_page_event_is_rejected() -> None:
    with pytest.raises(ValueError):
        MessengerAdapter().parse_inbound({"object": "instagram", "entry": []})


async def test_sending_uses_the_send_api_with_messaging_type_response() -> None:
    calls: list[tuple[str, dict]] = []

    async def transport(method: str, url: str, *, json: dict):
        calls.append((url, json))
        return 200, {"message_id": "m_1234", "recipient_id": PSID}

    adapter = MessengerAdapter(transport=transport)
    result = await adapter.send_message(
        to_number=PSID,
        body="on its way",
        channel_config={"page_token": PAGE_TOKEN, "app_secret": APP_SECRET, "verify_token": VERIFY_TOKEN},
    )
    assert result.provider_message_id == "m_1234"
    url, payload = calls[0]
    assert url.startswith("https://graph.facebook.com/v27.0/me/messages?access_token=")
    assert payload == {
        "recipient": {"id": PSID},
        "messaging_type": "RESPONSE",
        "message": {"text": "on its way"},
    }


async def test_sending_audio_uses_an_attachment_object() -> None:
    calls: list[dict] = []

    async def transport(method: str, url: str, *, json: dict):
        calls.append(json)
        return 200, {"message_id": "m_audio"}

    adapter = MessengerAdapter(transport=transport)
    await adapter.send_audio(
        to_number=PSID,
        audio_url="https://cdn.example/reply.mp3",
        channel_config={"page_token": PAGE_TOKEN, "app_secret": APP_SECRET, "verify_token": VERIFY_TOKEN},
    )
    assert calls[0]["message"]["attachment"] == {
        "type": "audio",
        "payload": {"url": "https://cdn.example/reply.mp3", "is_reusable": False},
    }


@pytest.mark.parametrize("bad", ["", "http://cdn.example/a.mp3", "/local/a.mp3"])
async def test_a_non_https_audio_url_is_refused(bad: str) -> None:
    adapter = MessengerAdapter(transport=lambda *a, **k: None)
    with pytest.raises(ChannelDeliveryError):
        await adapter.send_audio(
            to_number=PSID,
            audio_url=bad,
            channel_config={"page_token": PAGE_TOKEN, "app_secret": APP_SECRET, "verify_token": VERIFY_TOKEN},
        )


async def test_over_long_text_is_refused_before_sending() -> None:
    adapter = MessengerAdapter(transport=lambda *a, **k: None)
    with pytest.raises(ChannelDeliveryError):
        await adapter.send_message(
            to_number=PSID,
            body="x" * (MESSENGER_MAX_TEXT + 1),
            channel_config={"page_token": PAGE_TOKEN, "app_secret": APP_SECRET, "verify_token": VERIFY_TOKEN},
        )


async def test_a_send_api_error_is_typed() -> None:
    async def transport(method: str, url: str, *, json: dict):
        return 400, {"error": {"message": "no permission"}}

    adapter = MessengerAdapter(transport=transport)
    with pytest.raises(ChannelDeliveryError):
        await adapter.send_message(
            to_number=PSID,
            body="hi",
            channel_config={"page_token": PAGE_TOKEN, "app_secret": APP_SECRET, "verify_token": VERIFY_TOKEN},
        )


def test_the_media_host_allowlist_is_parsed_and_empty_means_nothing() -> None:
    assert media_hosts_from_config("") == ()
    assert media_hosts_from_config(" cdn.example , scontent.example ") == ("cdn.example", "scontent.example")


# --------------------------------------------------------------------------- #
# the webhook, end to end
# --------------------------------------------------------------------------- #

async def test_a_message_is_recorded_once(
    client: AsyncClient, db: AsyncSession, tenant_a, owner_a, messenger_env
) -> None:
    await register_channel(client, owner_a)
    first = await post(client, page_event())
    second = await post(client, page_event())

    assert first.json()["duplicate"] is False
    assert second.json()["duplicate"] is True
    assert await db.scalar(select(func.count()).select_from(MessageWebhookReceipt)) == 1


async def test_a_delivery_receipt_is_acknowledged_and_ignored(
    client: AsyncClient, messenger_env
) -> None:
    payload = {
        "object": "page",
        "entry": [{"id": "1", "time": 1, "messaging": [{"sender": {"id": PSID}, "delivery": {"mids": [MID]}}]}],
    }
    resp = await post(client, payload)
    assert resp.status_code == 200
    assert resp.json() == {"ok": True, "ignored": "no_message_event"}


async def test_a_typed_stop_is_recognised_and_the_limit_stated(
    client: AsyncClient, db: AsyncSession, tenant_a, owner_a, messenger_env
) -> None:
    await register_channel(client, owner_a)
    body = (await post(client, page_event(text="STOP"))).json()
    assert body["keyword"].upper() == "STOP"
    assert body["dnc_applied"] is False
    assert body["dnc_reason"] == "messenger_has_no_e164_identity"


async def test_an_audio_attachment_is_not_fetched_without_an_allowlist(
    client: AsyncClient, db: AsyncSession, tenant_a, owner_a, messenger_env
) -> None:
    """The refusal is the feature: Meta's host is not this repository's to trust."""
    await register_channel(client, owner_a)
    body = (await post(client, audio_event())).json()
    assert body["voice_note_problem"] == "messenger_media_host_unverified"


async def test_an_allowlisted_host_is_transcribed_and_keyed(
    client: AsyncClient, db: AsyncSession, tenant_a, owner_a, messenger_env, monkeypatch
) -> None:
    async def fake_download(url, *, allowed_hosts=(), transport=None, max_bytes=None):
        assert url == "https://cdn.example/voice/a.mp4"
        assert allowed_hosts == ("cdn.example",)
        return b"audio-bytes", "audio/mpeg"

    async def fake_transcribe(audio, *, content_type, api_key, model, language):
        return voice_notes.Transcript(text="Stop.", provider="deepgram", model=model, language=language)

    monkeypatch.setattr(settings, "messenger_media_hosts", "cdn.example")
    monkeypatch.setattr(voice_notes, "download_meta_attachment", fake_download)
    monkeypatch.setattr(voice_notes, "transcribe", fake_transcribe)
    await register_channel(client, owner_a)

    body = (await post(client, audio_event())).json()
    assert body["voice_note_problem"] == ""
    assert body["keyword"].upper() == "STOP"       # spoken "Stop." became STOP


async def test_a_host_outside_the_allowlist_is_refused_by_the_downloader() -> None:
    with pytest.raises(voice_notes.VoiceNoteError) as exc:
        await voice_notes.download_meta_attachment(
            "https://evil.example/a.mp3", allowed_hosts=("cdn.example",)
        )
    assert exc.value.code == "VOICE_NOTE_URL_HOST_NOT_ALLOWED"


async def test_an_empty_allowlist_refuses_everything() -> None:
    with pytest.raises(voice_notes.VoiceNoteError) as exc:
        await voice_notes.download_meta_attachment("https://cdn.example/a.mp3", allowed_hosts=())
    assert exc.value.code == "MESSENGER_MEDIA_HOST_UNVERIFIED"


async def test_a_non_page_object_is_acknowledged(client: AsyncClient, messenger_env) -> None:
    resp = await post(client, {"object": "instagram", "entry": []})
    assert resp.status_code == 200
    assert resp.json() == {"ok": True, "ignored": "not_a_page_event"}


async def test_the_webhook_answers_when_no_tenant_is_configured(
    client: AsyncClient, messenger_env
) -> None:
    resp = await post(client, page_event())
    assert resp.status_code == 200
    assert resp.json()["ok"] is True


def test_the_adapter_refuses_to_send_when_unconfigured(monkeypatch) -> None:
    monkeypatch.setattr(settings, "messenger_page_token", "")
    adapter = MessengerAdapter()
    with pytest.raises(ChannelNotConfiguredError):
        import asyncio

        asyncio.get_event_loop().run_until_complete(adapter.send_message(to_number=PSID, body="hi"))
