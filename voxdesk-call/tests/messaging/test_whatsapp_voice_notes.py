"""F6: WhatsApp voice notes — the spoken word reaches the same code path as text.

The defect being closed is an asymmetry nobody notices until it matters: a customer
who typed "stop" was opted out, and a customer who *said* "stop" into a voice note
was invisible, because a voice note arrives with an empty ``Body`` and the pipeline
never looked at ``MediaContentType*``.

Three groups of tests:

* **Recognition and fetching.** Audio is identified by its declared content type,
  never by a URL pattern; the download carries Twilio basic auth; and the media URL
  — which arrives inside a webhook body, so it is attacker-influenced — is refused
  unless it is https and on Twilio's own host. Size and redirects are bounded.
* **Transcription.** A missing key is a typed refusal, not an empty transcript: an
  empty string is indistinguishable from "the customer said nothing" and would drop
  the message silently. The request shape and the defensive parse are both asserted
  against an injected transport.
* **The webhook.** End to end through `/api/channels/webhook/whatsapp` with a real
  HMAC signature: a spoken STOP opts the customer out, an unconfigured transcriber
  answers 200 with a sentence a person can act on, and a failed read still records
  the receipt.
"""

from __future__ import annotations

import pytest
from httpx import AsyncClient
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession
from twilio.request_validator import RequestValidator

from app.core.config import settings
from app.db.models import MessageWebhookReceipt
from app.messaging import voice_notes
from app.messaging.channels.base import ChannelDeliveryError
from app.messaging.channels.twilio_whatsapp import TwilioWhatsAppAdapter
from app.telephony import dnc
from tests.conftest import auth_headers

MEDIA_URL = "https://api.twilio.com/2010-04-01/Accounts/AC_wa_live/Media/ME123"
OGG = "audio/ogg"


def voice_payload(**overrides: str) -> dict[str, str]:
    payload = {
        "From": "whatsapp:+14155550188",
        "To": "whatsapp:+14155238886",
        "Body": "",
        "MessageSid": "SM_voice_1",
        "NumMedia": "1",
        "MediaUrl0": MEDIA_URL,
        "MediaContentType0": "audio/ogg; codecs=opus",
    }
    payload.update(overrides)
    return payload


# --------------------------------------------------------------------------- #
# recognition
# --------------------------------------------------------------------------- #

def test_a_voice_note_is_recognised_by_content_type() -> None:
    note = voice_notes.voice_note_from_payload(voice_payload())
    assert note is not None
    assert note.url == MEDIA_URL
    assert note.content_type == "audio/ogg"      # parameters stripped
    assert note.is_ogg is True


def test_a_photo_is_not_a_voice_note() -> None:
    payload = voice_payload(**{"MediaContentType0": "image/jpeg"})
    assert voice_notes.voice_note_from_payload(payload) is None


def test_a_payload_without_content_types_does_not_guess() -> None:
    payload = voice_payload()
    payload.pop("MediaContentType0")
    assert voice_notes.voice_note_from_payload(payload) is None


def test_the_audio_attachment_is_found_after_an_image() -> None:
    payload = voice_payload(
        **{
            "NumMedia": "2",
            "MediaContentType0": "image/png",
            "MediaUrl1": MEDIA_URL,
            "MediaContentType1": "audio/mpeg",
        }
    )
    note = voice_notes.voice_note_from_payload(payload)
    assert note is not None
    assert note.content_type == "audio/mpeg"


@pytest.mark.parametrize(
    "declared, expected",
    [
        ("audio/ogg", True),
        ("AUDIO/OGG", True),
        ("audio/ogg; codecs=opus", True),
        ("audio/mpeg; charset=binary", True),
        ("image/ogg", False),
        ("application/ogg", False),
        ("", False),
    ],
)
def test_content_type_matching_is_normalised_and_strict(declared: str, expected: bool) -> None:
    assert voice_notes.is_audio_content_type(declared) is expected


# --------------------------------------------------------------------------- #
# fetching: bounded, authenticated, and host-checked
# --------------------------------------------------------------------------- #

@pytest.mark.parametrize(
    "url, code",
    [
        ("http://api.twilio.com/media/1", "VOICE_NOTE_URL_NOT_HTTPS"),
        ("https://evil.example/media/1", "VOICE_NOTE_URL_NOT_TWILIO"),
        ("https://api.twilio.com.evil.example/media/1", "VOICE_NOTE_URL_NOT_TWILIO"),
        ("https://169.254.169.254/latest/meta-data", "VOICE_NOTE_URL_NOT_TWILIO"),
    ],
)
async def test_media_from_anywhere_but_twilio_is_refused(url: str, code: str) -> None:
    media = voice_notes.VoiceNoteMedia(url=url, content_type=OGG)
    with pytest.raises(voice_notes.VoiceNoteError) as exc:
        await voice_notes.download_voice_note(media, account_sid="AC", auth_token="tok")
    assert exc.value.code == code


async def test_a_download_without_credentials_is_refused() -> None:
    media = voice_notes.VoiceNoteMedia(url=MEDIA_URL, content_type=OGG)
    with pytest.raises(voice_notes.VoiceNoteError) as exc:
        await voice_notes.download_voice_note(media, account_sid="", auth_token="")
    assert exc.value.code == "VOICE_NOTE_CREDENTIALS_MISSING"


async def test_the_download_carries_the_account_credentials_and_a_size_cap() -> None:
    seen: dict[str, object] = {}

    async def transport(method: str, url: str, *, auth, max_bytes: int):
        seen.update({"method": method, "url": url, "auth": auth, "max_bytes": max_bytes})
        return 200, b"OggS" + b"\x00" * 64

    audio, served = await voice_notes.download_voice_note(
        voice_notes.VoiceNoteMedia(url=MEDIA_URL, content_type=OGG),
        account_sid="AC_wa_live",
        auth_token="tok",
        transport=transport,
        max_bytes=1024,
    )
    assert seen == {"method": "GET", "url": MEDIA_URL, "auth": ("AC_wa_live", "tok"), "max_bytes": 1024}
    assert audio.startswith(b"OggS")
    assert served == OGG


@pytest.mark.parametrize(
    "status, payload, code",
    [
        (302, b"", "VOICE_NOTE_REDIRECT_REFUSED"),
        (404, b"", "VOICE_NOTE_DOWNLOAD_FAILED"),
        (200, b"", "VOICE_NOTE_EMPTY"),
        (200, b"x" * 2048, "VOICE_NOTE_TOO_LARGE"),
    ],
)
async def test_a_download_that_cannot_be_trusted_is_refused(status: int, payload: bytes, code: str) -> None:
    async def transport(method: str, url: str, *, auth, max_bytes: int):
        return status, payload

    with pytest.raises(voice_notes.VoiceNoteError) as exc:
        await voice_notes.download_voice_note(
            voice_notes.VoiceNoteMedia(url=MEDIA_URL, content_type=OGG),
            account_sid="AC",
            auth_token="tok",
            transport=transport,
            max_bytes=1024,
        )
    assert exc.value.code == code


# --------------------------------------------------------------------------- #
# transcription
# --------------------------------------------------------------------------- #

async def test_transcription_without_a_key_is_a_refusal_not_an_empty_string() -> None:
    with pytest.raises(voice_notes.VoiceNoteError) as exc:
        await voice_notes.transcribe(b"OggS", content_type=OGG, api_key="")
    assert exc.value.code == "VOICE_NOTE_STT_NOT_CONFIGURED"
    assert exc.value.status_code == 503


async def test_the_transcription_request_carries_the_model_and_locale() -> None:
    seen: dict[str, object] = {}

    async def transport(method: str, url: str, *, headers, content):
        seen.update({"method": method, "url": url, "headers": headers, "content": content})
        return 200, {
            "results": {
                "channels": [
                    {"alternatives": [{"transcript": "stop please", "confidence": 0.97}]}
                ]
            }
        }

    transcript = await voice_notes.transcribe(
        b"OggS-audio",
        content_type="audio/ogg",
        api_key="dg-key",
        model="nova-3",
        language="bn",
        transport=transport,
    )
    assert transcript.text == "stop please"
    assert transcript.confidence == pytest.approx(0.97)
    assert transcript.language == "bn"
    url = str(seen["url"])
    assert "model=nova-3" in url and "language=bn" in url and "smart_format=true" in url
    assert seen["headers"]["Authorization"] == "Token dg-key"
    assert seen["headers"]["Content-Type"] == "audio/ogg"
    assert seen["content"] == b"OggS-audio"


async def test_an_empty_transcript_is_an_empty_answer_not_a_failure() -> None:
    async def transport(method: str, url: str, *, headers, content):
        return 200, {"results": {"channels": [{"alternatives": [{"transcript": "", "confidence": 0.0}]}]}}

    transcript = await voice_notes.transcribe(b"OggS", content_type=OGG, api_key="k", transport=transport)
    assert transcript.text == ""
    assert transcript.as_dict()["text"] == ""


@pytest.mark.parametrize(
    "payload",
    [{}, {"results": None}, {"results": {"channels": []}}, {"results": {"channels": [{}]}}, [], "nonsense"],
)
def test_a_garbled_transcription_response_becomes_an_empty_transcript(payload) -> None:
    transcript = voice_notes.parse_transcript(payload, model="nova-3", language="en")
    assert transcript.text == ""
    assert transcript.confidence is None


async def test_a_provider_error_is_a_typed_failure() -> None:
    async def transport(method: str, url: str, *, headers, content):
        return 401, {"err_msg": "bad token"}

    with pytest.raises(voice_notes.VoiceNoteError) as exc:
        await voice_notes.transcribe(b"OggS", content_type=OGG, api_key="k", transport=transport)
    assert exc.value.code == "VOICE_NOTE_STT_FAILED"


# --------------------------------------------------------------------------- #
# the adapter
# --------------------------------------------------------------------------- #

def test_the_adapter_surfaces_the_voice_note_on_the_event() -> None:
    event = TwilioWhatsAppAdapter().parse_inbound(voice_payload())
    assert event.voice_note_url == MEDIA_URL
    assert event.voice_note_content_type == "audio/ogg"
    assert event.media_content_types == ["audio/ogg"]
    assert event.body == ""


def test_a_text_message_carries_no_voice_note() -> None:
    event = TwilioWhatsAppAdapter().parse_inbound(
        {"From": "whatsapp:+14155550188", "To": "whatsapp:+14155238886", "Body": "hello", "MessageSid": "SM_1"}
    )
    assert event.voice_note_url is None
    assert event.media_urls == []


async def test_sending_a_voice_note_sets_the_media_url_and_caption() -> None:
    calls: list[dict] = []

    async def transport(method: str, url: str, *, auth, data: dict):
        calls.append({"method": method, "url": url, "auth": auth, "data": data})
        return 201, {"sid": "SM_voice_out", "status": "queued"}

    adapter = TwilioWhatsAppAdapter(transport=transport)
    cfg = {"account_sid": "AC", "auth_token": "tok", "whatsapp_number": "whatsapp:+14155238886"}
    result = await adapter.send_voice_note(
        to_number="+14155550188",
        audio_url="https://cdn.example/notes/reply.ogg",
        caption="Here is your summary",
        channel_config=cfg,
    )
    assert result.provider_message_id == "SM_voice_out"
    assert calls[0]["data"]["MediaUrl"] == "https://cdn.example/notes/reply.ogg"
    assert calls[0]["data"]["Body"] == "Here is your summary"
    assert calls[0]["data"]["To"] == "whatsapp:+14155550188"


@pytest.mark.parametrize("bad_url", ["", "/var/notes/a.ogg", "http://cdn.example/a.ogg"])
async def test_a_voice_note_that_twilio_cannot_fetch_is_refused(bad_url: str) -> None:
    adapter = TwilioWhatsAppAdapter(transport=lambda *a, **k: None)
    with pytest.raises(ChannelDeliveryError):
        await adapter.send_voice_note(
            to_number="+14155550188",
            audio_url=bad_url,
            channel_config={"account_sid": "AC", "auth_token": "tok", "whatsapp_number": "whatsapp:+1"},
        )


# --------------------------------------------------------------------------- #
# the webhook, end to end
# --------------------------------------------------------------------------- #

async def _register_channel(client, owner_a, auth_token: str) -> None:
    headers = await auth_headers(client, owner_a)
    created = await client.post(
        "/api/channels",
        headers=headers,
        json={
            "channel_type": "whatsapp",
            "provider": "twilio",
            "config": {"whatsapp_number": "whatsapp:+14155238886"},
            "is_active": True,
        },
    )
    assert created.status_code == 201, created.text


async def _post_signed(client, form: dict[str, str], auth_token: str):
    signature = RequestValidator(auth_token).compute_signature(
        "http://test/api/channels/webhook/whatsapp", form
    )
    return await client.post(
        "/api/channels/webhook/whatsapp", data=form, headers={"X-Twilio-Signature": signature}
    )


@pytest.fixture
def whatsapp_env(monkeypatch):
    token = "wa_voice_secret_77"
    monkeypatch.setattr(settings, "twilio_account_sid", "AC_wa_live")
    monkeypatch.setattr(settings, "twilio_auth_token", token)
    monkeypatch.setattr(settings, "twilio_whatsapp_number", "whatsapp:+14155238886")
    monkeypatch.setattr(settings, "deepgram_api_key", "dg-key")
    monkeypatch.setattr(settings, "voice_note_stt_api_key", "")
    monkeypatch.setattr(settings, "voice_note_stt_model", "nova-3")
    monkeypatch.setattr(settings, "voice_note_language", "en")
    return token


@pytest.fixture
def spoken(monkeypatch):
    """Stub the two network seams and record how they were called."""
    seen = {"downloads": [], "transcripts": []}

    async def fake_download(media, *, account_sid, auth_token, max_bytes):
        seen["downloads"].append((media.url, media.content_type, account_sid, max_bytes))
        return b"OggS-voice", "audio/ogg"

    async def fake_transcribe(audio, *, content_type, api_key, model, language):
        seen["transcripts"].append((audio, content_type, api_key, model, language))
        # Exactly what a transcriber returns for a spoken "stop": a word and a
        # full stop, not the uppercase token a person types.
        return voice_notes.Transcript(
            text="Stop.", provider="deepgram", model=model, language=language
        )

    monkeypatch.setattr(voice_notes, "download_voice_note", fake_download)
    monkeypatch.setattr(voice_notes, "transcribe", fake_transcribe)
    return seen


async def test_a_spoken_stop_opts_the_customer_out(
    client: AsyncClient, db: AsyncSession, tenant_a, owner_a, whatsapp_env, spoken
) -> None:
    """The whole point of F6: words that were only ever audio now count."""
    await _register_channel(client, owner_a, whatsapp_env)

    resp = await _post_signed(client, voice_payload(), whatsapp_env)

    assert resp.status_code == 200, resp.text
    assert "unsubscribed" in resp.text.lower()
    assert await dnc.is_dnc(db, tenant_id=tenant_a.id, phone="+14155550188") is True
    assert spoken["transcripts"][0][2] == "dg-key"           # the key reached the client
    assert spoken["transcripts"][0][3] == "nova-3"
    assert spoken["downloads"][0][0] == MEDIA_URL
    assert spoken["downloads"][0][2] == "AC_wa_live"         # basic-auth account


async def test_a_spoken_sentence_that_merely_contains_stop_does_not_opt_out(
    client: AsyncClient, db: AsyncSession, tenant_a, owner_a, whatsapp_env, monkeypatch
) -> None:
    """Exact-match semantics survive the transcript: "don't stop the music" is not STOP."""
    async def download(media, *, account_sid, auth_token, max_bytes):
        return b"OggS-voice", "audio/ogg"

    async def transcribe(audio, *, content_type, api_key, model, language):
        return voice_notes.Transcript(
            text="please don't stop the music", provider="deepgram", model=model, language=language
        )

    monkeypatch.setattr(voice_notes, "download_voice_note", download)
    monkeypatch.setattr(voice_notes, "transcribe", transcribe)
    await _register_channel(client, owner_a, whatsapp_env)

    resp = await _post_signed(client, voice_payload(**{"MessageSid": "SM_voice_song"}), whatsapp_env)

    assert resp.status_code == 200
    assert await dnc.is_dnc(db, tenant_id=tenant_a.id, phone="+14155550188") is False


@pytest.mark.parametrize(
    "spoken, expected",
    [
        ("Stop.", "Stop"),
        ("  STOP!  ", "STOP"),
        ("\u201cstop\u201d", "stop"),
        ("stop please", "stop please"),
        ("", ""),
    ],
)
def test_spoken_punctuation_is_trimmed_but_words_are_not(spoken: str, expected: str) -> None:
    assert voice_notes.normalise_spoken_keyword(spoken) == expected


async def test_an_unconfigured_transcriber_answers_with_honest_copy(
    client: AsyncClient, db: AsyncSession, tenant_a, owner_a, whatsapp_env, monkeypatch
) -> None:
    monkeypatch.setattr(settings, "deepgram_api_key", "")
    await _register_channel(client, owner_a, whatsapp_env)

    resp = await _post_signed(client, voice_payload(), whatsapp_env)

    assert resp.status_code == 200
    assert "not enabled" in resp.text.lower()
    assert await dnc.is_dnc(db, tenant_id=tenant_a.id, phone="+14155550188") is False


async def test_a_failed_read_still_records_the_receipt(
    client: AsyncClient, db: AsyncSession, tenant_a, owner_a, whatsapp_env, monkeypatch
) -> None:
    async def failing_download(media, *, account_sid, auth_token, max_bytes):
        raise voice_notes.VoiceNoteError(502, "VOICE_NOTE_DOWNLOAD_FAILED", "nope")

    monkeypatch.setattr(voice_notes, "download_voice_note", failing_download)
    await _register_channel(client, owner_a, whatsapp_env)

    resp = await _post_signed(client, voice_payload(**{"MessageSid": "SM_voice_fail"}), whatsapp_env)

    assert resp.status_code == 200
    assert "could not read" in resp.text.lower()
    receipts = await db.scalar(
        select(func.count())
        .select_from(MessageWebhookReceipt)
        .where(MessageWebhookReceipt.provider_message_id == "SM_voice_fail")
    )
    assert receipts == 1


async def test_an_empty_transcript_says_so_instead_of_guessing(
    client: AsyncClient, db: AsyncSession, tenant_a, owner_a, whatsapp_env, monkeypatch
) -> None:
    async def silent_download(media, *, account_sid, auth_token, max_bytes):
        return b"OggS-silence", "audio/ogg"

    async def silent_transcribe(audio, *, content_type, api_key, model, language):
        return voice_notes.Transcript(text="", provider="deepgram", model=model, language=language)

    monkeypatch.setattr(voice_notes, "download_voice_note", silent_download)
    monkeypatch.setattr(voice_notes, "transcribe", silent_transcribe)
    await _register_channel(client, owner_a, whatsapp_env)

    resp = await _post_signed(client, voice_payload(**{"MessageSid": "SM_voice_silent"}), whatsapp_env)

    assert resp.status_code == 200
    assert "could not hear" in resp.text.lower()


async def test_a_text_message_still_works_unchanged(
    client: AsyncClient, db: AsyncSession, tenant_a, owner_a, whatsapp_env, spoken
) -> None:
    """Regression: adding audio must not disturb the text path."""
    await _register_channel(client, owner_a, whatsapp_env)
    form = {
        "From": "whatsapp:+14155550188",
        "To": "whatsapp:+14155238886",
        "Body": "hello there",
        "MessageSid": "SM_text_only",
    }
    resp = await _post_signed(client, form, whatsapp_env)
    assert resp.status_code == 200
    assert spoken["transcripts"] == []          # no audio, no transcription
    assert "<Message>" not in resp.text         # ordinary message: empty TwiML
