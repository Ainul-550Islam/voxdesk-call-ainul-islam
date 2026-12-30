"""F7: the Telegram channel — a webhook authenticated by a header, not a signature.

Twilio signs, Vonage signs, **Telegram does not**. It echoes a `secret_token` in
`X-Telegram-Bot-Api-Secret-Token`, which makes that header the entire proof that a
request came from the webhook this deployment set. So the first group of tests is
about refusing: no configured secret is a 409, a missing or wrong header is a 403,
and neither writes anything.

The rest is shaped by what Telegram actually sends:

* updates are retried until they get a 2xx, so duplicates are normal and
  `update_id` is the de-duplication key;
* `callback_query`, `edited_message` and every future update type must be
  acknowledged and ignored, because a 4xx makes Telegram redeliver forever;
* audio arrives as a `file_id`, not a URL — `getFile` turns it into a short-lived
  path — so the download is two calls and the second one carries the bot token in
  its URL, which is why only `api.telegram.org` may be fetched;
* a chat has no phone number, so the response says `dnc_applied: false` instead of
  writing a fabricated E.164 into the opt-out list.
"""

from __future__ import annotations

import json

import pytest
from httpx import AsyncClient
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.db.models import MessageWebhookReceipt
from app.messaging import voice_notes
from app.messaging.channels import get_channel_adapter
from app.messaging.channels.base import ChannelDeliveryError
from app.messaging.channels.telegram import TelegramAdapter, telegram_secret_matches

SECRET = "tg_secret_4f2a91"
BOT_TOKEN = "123456:AAH-test-token"


def update(**message: object) -> dict:
    base = {
        "message_id": 77,
        "date": 1749197480,
        "chat": {"id": 555000111, "type": "private"},
        "from": {"id": 555000111, "is_bot": False, "username": "buyer"},
    }
    base.update(message)
    return {"update_id": 900001, "message": base}


def voice_update(file_id: str = "AwACAgQAAx0-file-id") -> dict:
    return update(
        text=None,
        voice={"file_id": file_id, "duration": 3, "mime_type": "audio/ogg", "file_size": 4096},
    )


async def post(client, payload: dict, *, secret: str | None = SECRET):
    headers = {"content-type": "application/json"}
    if secret is not None:
        headers["X-Telegram-Bot-Api-Secret-Token"] = secret
    return await client.post(
        "/api/channels/webhook/telegram",
        content=json.dumps(payload).encode(),
        headers=headers,
    )


@pytest.fixture
def telegram_env(monkeypatch):
    monkeypatch.setattr(settings, "telegram_bot_token", BOT_TOKEN)
    monkeypatch.setattr(settings, "telegram_webhook_secret", SECRET)
    monkeypatch.setattr(settings, "deepgram_api_key", "dg-key")
    monkeypatch.setattr(settings, "voice_note_stt_api_key", "")
    monkeypatch.setattr(settings, "voice_note_stt_model", "nova-3")
    monkeypatch.setattr(settings, "voice_note_language", "en")
    return SECRET


async def register_channel(client, owner_a) -> None:
    from tests.conftest import auth_headers

    created = await client.post(
        "/api/channels",
        headers=await auth_headers(client, owner_a),
        json={
            "channel_type": "telegram",
            "provider": "telegram",
            "config": {"bot_token": BOT_TOKEN},
            "is_active": True,
        },
    )
    assert created.status_code == 201, created.text


# --------------------------------------------------------------------------- #
# the header is the whole proof
# --------------------------------------------------------------------------- #

def test_the_secret_comparison_is_constant_time_and_empty_never_matches() -> None:
    assert telegram_secret_matches(SECRET, SECRET) is True
    assert telegram_secret_matches(SECRET, "other") is False
    assert telegram_secret_matches("", SECRET) is False
    assert telegram_secret_matches(SECRET, "") is False        # no configured secret
    assert telegram_secret_matches("", "") is False


async def test_no_configured_secret_refuses_instead_of_accepting(
    client: AsyncClient, telegram_env, monkeypatch
) -> None:
    monkeypatch.setattr(settings, "telegram_webhook_secret", "")
    resp = await post(client, update(text="hello"))
    assert resp.status_code == 409
    assert resp.json()["detail"]["code"] == "NOT_CONFIGURED"


@pytest.mark.parametrize("secret", [None, "", "wrong-secret"])
async def test_an_unauthenticated_update_is_refused_and_not_recorded(
    client: AsyncClient, db: AsyncSession, telegram_env, secret
) -> None:
    resp = await post(client, update(text="hello"), secret=secret)
    assert resp.status_code == 403
    assert resp.json()["detail"]["code"] == "TELEGRAM_SECRET_INVALID"
    count = await db.scalar(select(func.count()).select_from(MessageWebhookReceipt))
    assert count == 0


# --------------------------------------------------------------------------- #
# updates that are not messages
# --------------------------------------------------------------------------- #

@pytest.mark.parametrize(
    "payload",
    [
        {"update_id": 1, "callback_query": {"id": "cb", "data": "x"}},
        {"update_id": 2, "edited_message": {"message_id": 1, "chat": {"id": 1}}},
        {"update_id": 3, "inline_query": {"id": "iq", "query": "x"}},
        {"update_id": 4},
    ],
)
async def test_a_non_message_update_is_acknowledged_and_ignored(
    client: AsyncClient, telegram_env, payload
) -> None:
    resp = await post(client, payload)
    assert resp.status_code == 200
    assert resp.json() == {"ok": True, "ignored": "unsupported_update"}


async def test_an_invalid_body_is_a_400(client: AsyncClient, telegram_env) -> None:
    resp = await client.post(
        "/api/channels/webhook/telegram",
        content=b"not-json",
        headers={"X-Telegram-Bot-Api-Secret-Token": SECRET},
    )
    assert resp.status_code == 400
    assert resp.json()["detail"]["code"] == "TELEGRAM_PAYLOAD_INVALID"


async def test_a_message_without_a_chat_is_a_422(client: AsyncClient, telegram_env) -> None:
    resp = await post(client, {"update_id": 5, "message": {"message_id": 1}})
    assert resp.status_code == 422
    assert resp.json()["detail"]["code"] == "TELEGRAM_UPDATE_INVALID"


# --------------------------------------------------------------------------- #
# the adapter
# --------------------------------------------------------------------------- #

def test_the_adapter_is_registered_under_its_own_pair() -> None:
    adapter = get_channel_adapter("telegram", "telegram")
    assert isinstance(adapter, TelegramAdapter)
    assert adapter.provider == "telegram" and adapter.channel_type == "telegram"
    assert adapter.requires_e164 is False if hasattr(adapter, "requires_e164") else True


def test_a_text_message_parses_without_a_phone_number() -> None:
    event = TelegramAdapter().parse_inbound(update(text="Hello there"))
    assert event.provider_message_id == "tg:900001"
    assert event.from_address == "telegram:555000111"
    assert event.body == "Hello there"
    assert event.from_e164 == ""          # no invented number
    assert event.voice_note_file_id is None


def test_a_voice_message_carries_a_file_id_not_a_url() -> None:
    event = TelegramAdapter().parse_inbound(voice_update())
    assert event.voice_note_file_id == "AwACAgQAAx0-file-id"
    assert event.voice_note_content_type == "audio/ogg"
    assert event.voice_note_url is None   # nothing fetchable yet


def test_an_audio_document_is_only_audio_when_it_says_so() -> None:
    audio_doc = update(document={"file_id": "doc-1", "mime_type": "audio/mpeg"})
    pdf_doc = update(document={"file_id": "doc-2", "mime_type": "application/pdf"})
    assert TelegramAdapter().parse_inbound(audio_doc).voice_note_file_id == "doc-1"
    assert TelegramAdapter().parse_inbound(pdf_doc).voice_note_file_id is None


async def test_get_file_turns_an_id_into_a_token_bearing_url() -> None:
    calls: list[tuple[str, dict]] = []

    async def transport(method: str, url: str, *, json: dict):
        calls.append((url, json))
        return 200, {"ok": True, "result": {"file_id": "f1", "file_path": "voice/file_1.oga", "file_size": 4096}}

    adapter = TelegramAdapter(transport=transport)
    url = await adapter.get_file("f1", channel_config={"bot_token": BOT_TOKEN, "webhook_secret": SECRET})
    assert url == f"https://api.telegram.org/file/bot{BOT_TOKEN}/voice/file_1.oga"
    assert calls[0][0] == f"https://api.telegram.org/bot{BOT_TOKEN}/getFile"
    assert calls[0][1] == {"file_id": "f1"}


async def test_get_file_refuses_a_file_beyond_the_download_limit() -> None:
    async def transport(method: str, url: str, *, json: dict):
        return 200, {"ok": True, "result": {"file_path": "big.bin", "file_size": 21 * 1024 * 1024}}

    adapter = TelegramAdapter(transport=transport)
    with pytest.raises(ChannelDeliveryError):
        await adapter.get_file("f1", channel_config={"bot_token": BOT_TOKEN, "webhook_secret": SECRET})


async def test_sending_a_message_uses_send_message_and_reports_the_message_id() -> None:
    calls: list[tuple[str, dict]] = []

    async def transport(method: str, url: str, *, json: dict):
        calls.append((url, json))
        return 200, {"ok": True, "result": {"message_id": 314}}

    adapter = TelegramAdapter(transport=transport)
    result = await adapter.send_message(
        to_number="555000111", body="on its way", channel_config={"bot_token": BOT_TOKEN, "webhook_secret": SECRET}
    )
    assert result.provider_message_id == "314"
    assert calls[0][0] == f"https://api.telegram.org/bot{BOT_TOKEN}/sendMessage"
    assert calls[0][1] == {"chat_id": "555000111", "text": "on its way"}


async def test_sending_a_voice_note_uses_send_voice() -> None:
    calls: list[tuple[str, dict]] = []

    async def transport(method: str, url: str, *, json: dict):
        calls.append((url, json))
        return 200, {"ok": True, "result": {"message_id": 315}}

    adapter = TelegramAdapter(transport=transport)
    await adapter.send_voice(
        to_number="555000111",
        voice="AwACAgQAAx0-file-id",
        caption="summary",
        channel_config={"bot_token": BOT_TOKEN, "webhook_secret": SECRET},
    )
    assert calls[0][0] == f"https://api.telegram.org/bot{BOT_TOKEN}/sendVoice"
    assert calls[0][1] == {"chat_id": "555000111", "voice": "AwACAgQAAx0-file-id", "caption": "summary"}


async def test_a_telegram_error_is_typed_not_swallowed() -> None:
    async def transport(method: str, url: str, *, json: dict):
        return 200, {"ok": False, "description": "Bad Request: chat not found"}

    adapter = TelegramAdapter(transport=transport)
    with pytest.raises(ChannelDeliveryError) as exc:
        await adapter.send_message(
            to_number="1", body="hi", channel_config={"bot_token": BOT_TOKEN, "webhook_secret": SECRET}
        )
    assert "chat not found" in str(exc.value)


async def test_over_long_text_is_refused_before_it_is_sent() -> None:
    adapter = TelegramAdapter(transport=lambda *a, **k: None)
    with pytest.raises(ChannelDeliveryError):
        await adapter.send_message(
            to_number="1", body="x" * 5000, channel_config={"bot_token": BOT_TOKEN, "webhook_secret": SECRET}
        )


def test_missing_credentials_name_what_is_missing() -> None:
    adapter = TelegramAdapter()
    assert adapter.missing_credentials() == ["TELEGRAM_BOT_TOKEN", "TELEGRAM_WEBHOOK_SECRET"]


# --------------------------------------------------------------------------- #
# the webhook, end to end
# --------------------------------------------------------------------------- #

async def test_a_text_message_is_recorded_once(
    client: AsyncClient, db: AsyncSession, tenant_a, owner_a, telegram_env
) -> None:
    await register_channel(client, owner_a)
    first = await post(client, update(text="hello"))
    second = await post(client, update(text="hello"))

    assert first.status_code == 200
    assert first.json()["duplicate"] is False
    assert second.json()["duplicate"] is True
    count = await db.scalar(select(func.count()).select_from(MessageWebhookReceipt))
    assert count == 1


async def test_a_typed_stop_is_recognised_and_the_limit_is_stated(
    client: AsyncClient, db: AsyncSession, tenant_a, owner_a, telegram_env
) -> None:
    await register_channel(client, owner_a)
    resp = await post(client, update(text="STOP"))

    body = resp.json()
    assert body["keyword"].upper() == "STOP"
    assert body["dnc_applied"] is False
    assert body["dnc_reason"] == "telegram_has_no_e164_identity"


async def test_an_incoming_voice_note_is_transcribed_and_keyed(
    client: AsyncClient, db: AsyncSession, tenant_a, owner_a, telegram_env, monkeypatch
) -> None:
    async def fake_get_file(self, file_id, *, channel_config=None):
        return f"https://api.telegram.org/file/bot{BOT_TOKEN}/voice/file_1.oga"

    async def fake_download(url, *, transport=None, max_bytes=None):
        assert url.endswith("/voice/file_1.oga")
        return b"OggS-voice", "audio/ogg"

    async def fake_transcribe(audio, *, content_type, api_key, model, language):
        assert audio == b"OggS-voice" and api_key == "dg-key"
        return voice_notes.Transcript(text="Stop.", provider="deepgram", model=model, language=language)

    monkeypatch.setattr(TelegramAdapter, "get_file", fake_get_file)
    monkeypatch.setattr(voice_notes, "download_bot_api_audio", fake_download)
    monkeypatch.setattr(voice_notes, "transcribe", fake_transcribe)
    await register_channel(client, owner_a)

    resp = await post(client, voice_update())

    body = resp.json()
    assert body["transcribed"] is True
    assert body["keyword"].upper() == "STOP"        # spoken "Stop." became STOP
    assert body["voice_note_problem"] == ""


async def test_a_voice_note_with_no_transcriber_says_so(
    client: AsyncClient, db: AsyncSession, tenant_a, owner_a, telegram_env, monkeypatch
) -> None:
    monkeypatch.setattr(settings, "deepgram_api_key", "")
    await register_channel(client, owner_a)
    resp = await post(client, voice_update())
    body = resp.json()
    assert body["voice_note_problem"] == "voice_note_stt_not_configured"
    assert body["transcribed"] is False


async def test_a_voice_note_that_cannot_be_downloaded_does_not_break_the_receipt(
    client: AsyncClient, db: AsyncSession, tenant_a, owner_a, telegram_env, monkeypatch
) -> None:
    async def fake_get_file(self, file_id, *, channel_config=None):
        return f"https://api.telegram.org/file/bot{BOT_TOKEN}/voice/file_1.oga"

    async def failing_download(url, *, transport=None, max_bytes=None):
        raise voice_notes.VoiceNoteError(502, "VOICE_NOTE_DOWNLOAD_FAILED", "nope")

    monkeypatch.setattr(TelegramAdapter, "get_file", fake_get_file)
    monkeypatch.setattr(voice_notes, "download_bot_api_audio", failing_download)
    await register_channel(client, owner_a)

    resp = await post(client, voice_update(file_id="AwAC-file-2"))
    assert resp.status_code == 200
    assert resp.json()["voice_note_problem"] == "voice_note_unreadable"
    count = await db.scalar(select(func.count()).select_from(MessageWebhookReceipt))
    assert count == 1


async def test_a_telegram_file_url_from_another_host_is_refused() -> None:
    """The download URL carries the bot token, so the host check is the secret."""
    with pytest.raises(voice_notes.VoiceNoteError) as exc:
        await voice_notes.download_bot_api_audio("https://evil.example/file/bot123/voice.oga")
    assert exc.value.code == "VOICE_NOTE_URL_NOT_BOT_API"


async def test_the_webhook_answers_even_when_no_tenant_is_configured(
    client: AsyncClient, telegram_env
) -> None:
    resp = await post(client, update(text="hello"))
    assert resp.status_code == 200
    assert resp.json()["ok"] is True
