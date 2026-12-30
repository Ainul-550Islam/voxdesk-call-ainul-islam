# File: app/messaging/voice_notes.py — F6: WhatsApp voice notes (inbound audio → words)
"""WhatsApp voice notes: find the audio, fetch it safely, turn it into words.

A WhatsApp voice note reaches Twilio as a ``MediaUrl0`` with an audio content
type and an empty ``Body``. Nothing in the previous pipeline looked at
``MediaContentType*``, so a customer who *said* "stop" was invisible to the
compliance keywords, while a customer who typed it was not. That asymmetry is the
reason this module exists: speech has to reach the same code path as text.

Three parts, each with a sharp edge:

* ``voice_note_from_payload`` — Twilio numbers media from 0 and states its type in
  ``MediaContentType{i}``. A payload with ``NumMedia=1`` and no type is not
  assumed to be audio; guessing wrong means transcribing a photo.
* ``download_voice_note`` — the media URL requires the account SID and token as
  HTTP basic auth, so the download cannot be a bare ``httpx.get``. It also has to
  be a bounded fetch: an unauthenticated-looking URL from a webhook body is an
  SSRF invitation, so the host must be Twilio's, the size is capped, and a
  redirect is refused rather than followed.
* ``transcribe`` — Deepgram's pre-recorded endpoint, same model family as the
  streaming path, called with the raw bytes and the declared content type. The
  response is parsed defensively: an empty transcript is a legitimate answer and
  must not become an exception.

No key, no transcription: ``transcribe`` raises ``VOICE_NOTE_STT_NOT_CONFIGURED``
instead of returning an empty string, because an empty string is indistinguishable
from "the customer said nothing" and would silently drop the message.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any, Callable, Mapping
from urllib.parse import urlparse

#: Twilio caps WhatsApp media at 16 MB; anything larger is refused before it is
#: downloaded rather than after it is in memory.
MAX_VOICE_NOTE_BYTES = 16 * 1024 * 1024

#: WhatsApp sends voice notes as Ogg/Opus. The rest are here because the same
#: field carries audio files a person forwarded, and they transcribe fine.
AUDIO_CONTENT_TYPES = frozenset(
    {
        "audio/ogg",
        "audio/opus",
        "audio/mpeg",
        "audio/mp3",
        "audio/mp4",
        "audio/m4a",
        "audio/aac",
        "audio/amr",
        "audio/wav",
        "audio/x-wav",
        "audio/webm",
        "audio/3gpp",
    }
)

#: Only Twilio's own media hosts may be fetched. The URL arrives in a webhook
#: body, which is attacker-influenced by definition.
ALLOWED_MEDIA_HOST_SUFFIXES = (".twilio.com",)
ALLOWED_MEDIA_HOSTS = frozenset({"api.twilio.com", "media.twilio.com"})

DEEPGRAM_LISTEN_URL = "https://api.deepgram.com/v1/listen"


class VoiceNoteError(Exception):
    """A refusal with a stable code, in the shape the channel routes already use."""

    def __init__(self, status_code: int, code: str, message: str) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.code = code
        self.message = message


@dataclass(frozen=True)
class VoiceNoteMedia:
    """One audio attachment from an inbound payload."""

    url: str
    content_type: str

    @property
    def is_ogg(self) -> bool:
        return self.content_type in {"audio/ogg", "audio/opus"}


@dataclass(frozen=True)
class Transcript:
    text: str
    provider: str
    model: str
    language: str
    confidence: float | None = None

    def as_dict(self) -> dict[str, Any]:
        return {
            "text": self.text,
            "provider": self.provider,
            "model": self.model,
            "language": self.language,
            "confidence": self.confidence,
        }


def normalize_content_type(value: str) -> str:
    """``audio/ogg; codecs=opus`` → ``audio/ogg``, lowercased."""
    return (value or "").split(";", 1)[0].strip().lower()


def is_audio_content_type(value: str) -> bool:
    return normalize_content_type(value) in AUDIO_CONTENT_TYPES


def voice_note_from_payload(payload: Mapping[str, Any]) -> VoiceNoteMedia | None:
    """The first audio attachment in a Twilio payload, or ``None``.

    ``NumMedia`` is trusted only as a bound: a payload that claims ten attachments
    but carries two URLs must not raise, and Twilio's own numbering is
    ``MediaUrl0…9``.
    """
    try:
        count = int(str(payload.get("NumMedia") or 0))
    except (TypeError, ValueError):
        count = 0
    for index in range(max(0, min(count, 10))):
        url = str(payload.get(f"MediaUrl{index}") or "").strip()
        declared = str(payload.get(f"MediaContentType{index}") or "").strip()
        if not url:
            continue
        if is_audio_content_type(declared):
            return VoiceNoteMedia(url=url, content_type=normalize_content_type(declared))
    return None


def _host_allowed(url: str) -> bool:
    host = (urlparse(url).hostname or "").lower()
    if not host:
        return False
    if host in ALLOWED_MEDIA_HOSTS:
        return True
    return any(host.endswith(suffix) for suffix in ALLOWED_MEDIA_HOST_SUFFIXES)


def _guard_url(url: str) -> str:
    if not url.startswith("https://"):
        raise VoiceNoteError(
            422, "VOICE_NOTE_URL_NOT_HTTPS", "WhatsApp media must be fetched over https."
        )
    if not _host_allowed(url):
        raise VoiceNoteError(
            422,
            "VOICE_NOTE_URL_NOT_TWILIO",
            "Refusing to fetch media from a host that is not Twilio's.",
        )
    return url


async def download_voice_note(
    media: VoiceNoteMedia,
    *,
    account_sid: str,
    auth_token: str,
    transport: Callable[..., Any] | None = None,
    max_bytes: int = MAX_VOICE_NOTE_BYTES,
) -> tuple[bytes, str]:
    """Fetch the audio. Returns ``(audio_bytes, content_type)``.

    ``transport`` is injected so the tests never touch the network; the default
    path uses one ``httpx.AsyncClient`` with ``follow_redirects=False``.
    """
    url = _guard_url(media.url)
    if not (account_sid or "").strip() or not (auth_token or "").strip():
        raise VoiceNoteError(
            503,
            "VOICE_NOTE_CREDENTIALS_MISSING",
            "Twilio credentials are required to download WhatsApp media.",
        )

    if transport is not None:
        status_code, body = await transport(
            "GET", url, auth=(account_sid, auth_token), max_bytes=max_bytes
        )
        response_headers: Mapping[str, str] = {}
    else:
        import httpx

        async with httpx.AsyncClient(timeout=15.0, follow_redirects=False) as client:
            response = await client.get(url, auth=(account_sid, auth_token))
        status_code = response.status_code
        body = response.content
        response_headers = dict(response.headers)

    if status_code in (301, 302, 303, 307, 308):
        raise VoiceNoteError(
            422, "VOICE_NOTE_REDIRECT_REFUSED", "WhatsApp media must not redirect elsewhere."
        )
    if status_code >= 400:
        raise VoiceNoteError(
            502,
            "VOICE_NOTE_DOWNLOAD_FAILED",
            f"Twilio returned HTTP {status_code} for the voice note.",
        )
    audio = bytes(body or b"")
    if not audio:
        raise VoiceNoteError(422, "VOICE_NOTE_EMPTY", "The voice note was empty.")
    if len(audio) > max_bytes:
        raise VoiceNoteError(
            413,
            "VOICE_NOTE_TOO_LARGE",
            f"The voice note exceeds the {max_bytes} byte limit.",
        )

    served = normalize_content_type(str(response_headers.get("content-type") or ""))
    if served and served.startswith("audio/"):
        return audio, served
    return audio, media.content_type


#: Telegram serves a bot's files from one host, and the URL embeds the bot token.
ALLOWED_BOT_FILE_HOSTS = frozenset({"api.telegram.org"})
#: `getFile` refuses to prepare anything larger than this.
BOT_FILE_MAX_BYTES = 20 * 1024 * 1024


async def download_bot_api_audio(
    url: str,
    *,
    transport: Callable[..., Any] | None = None,
    max_bytes: int = BOT_FILE_MAX_BYTES,
) -> tuple[bytes, str]:
    """Download a Telegram file. No basic auth — the token is already in the path.

    That is exactly why the host check is strict: the URL carries a bearer
    credential, so fetching it from anywhere but `api.telegram.org` would hand the
    bot token to a third party. Redirects are refused for the same reason.
    """
    parsed = urlparse(url)
    if parsed.scheme != "https":
        raise VoiceNoteError(422, "VOICE_NOTE_URL_NOT_HTTPS", "Bot API files must be fetched over https.")
    if (parsed.hostname or "").lower() not in ALLOWED_BOT_FILE_HOSTS:
        raise VoiceNoteError(
            422,
            "VOICE_NOTE_URL_NOT_BOT_API",
            "Refusing to fetch a bot file from a host that is not api.telegram.org.",
        )

    if transport is not None:
        status_code, body = await transport("GET", url, max_bytes=max_bytes)
        response_headers: Mapping[str, str] = {}
    else:
        import httpx

        async with httpx.AsyncClient(timeout=20.0, follow_redirects=False) as client:
            response = await client.get(url)
        status_code = response.status_code
        body = response.content
        response_headers = dict(response.headers)

    if status_code in (301, 302, 303, 307, 308):
        raise VoiceNoteError(422, "VOICE_NOTE_REDIRECT_REFUSED", "Bot API files must not redirect.")
    if status_code >= 400:
        raise VoiceNoteError(
            502, "VOICE_NOTE_DOWNLOAD_FAILED", f"Telegram returned HTTP {status_code} for the file."
        )
    audio = bytes(body or b"")
    if not audio:
        raise VoiceNoteError(422, "VOICE_NOTE_EMPTY", "The Telegram file was empty.")
    if len(audio) > max_bytes:
        raise VoiceNoteError(
            413, "VOICE_NOTE_TOO_LARGE", f"The Telegram file exceeds the {max_bytes} byte limit."
        )
    served = normalize_content_type(str(response_headers.get("content-type") or ""))
    return audio, served if served.startswith("audio/") else "audio/ogg"


#: Messenger attachments live on Meta-hosted URLs whose hosts are not documented
#: as a stable list, so they are operator configuration rather than a constant.
META_ATTACHMENT_MAX_BYTES = 25 * 1024 * 1024


async def download_meta_attachment(
    url: str,
    *,
    allowed_hosts: tuple[str, ...] = (),
    transport: Callable[..., Any] | None = None,
    max_bytes: int = META_ATTACHMENT_MAX_BYTES,
) -> tuple[bytes, str]:
    """Fetch a Messenger audio attachment from an operator-approved host.

    An empty allowlist refuses everything. That is the point: the URL arrives inside
    a webhook body, the hosts are not a documented constant, and fetching an
    arbitrary URL from a webhook handler is an SSRF waiting to happen. The error code
    says exactly that so an operator knows what to configure.
    """
    parsed = urlparse(url)
    host = (parsed.hostname or "").lower()
    if parsed.scheme != "https":
        raise VoiceNoteError(422, "VOICE_NOTE_URL_NOT_HTTPS", "Messenger attachments must be fetched over https.")
    if not allowed_hosts:
        raise VoiceNoteError(
            409,
            "MESSENGER_MEDIA_HOST_UNVERIFIED",
            "No Messenger media host is allowlisted (MESSENGER_MEDIA_HOSTS is empty).",
        )
    if not any(host == allowed or host.endswith("." + allowed.lstrip(".")) for allowed in allowed_hosts):
        raise VoiceNoteError(
            422,
            "VOICE_NOTE_URL_HOST_NOT_ALLOWED",
            "Refusing to fetch a Messenger attachment from a host that is not allowlisted.",
        )

    if transport is not None:
        status_code, body = await transport("GET", url, max_bytes=max_bytes)
        response_headers: Mapping[str, str] = {}
    else:
        import httpx

        async with httpx.AsyncClient(timeout=20.0, follow_redirects=False) as client:
            response = await client.get(url)
        status_code = response.status_code
        body = response.content
        response_headers = dict(response.headers)

    if status_code in (301, 302, 303, 307, 308):
        raise VoiceNoteError(422, "VOICE_NOTE_REDIRECT_REFUSED", "Messenger attachments must not redirect.")
    if status_code >= 400:
        raise VoiceNoteError(
            502, "VOICE_NOTE_DOWNLOAD_FAILED", f"Messenger returned HTTP {status_code} for the attachment."
        )
    audio = bytes(body or b"")
    if not audio:
        raise VoiceNoteError(422, "VOICE_NOTE_EMPTY", "The Messenger attachment was empty.")
    if len(audio) > max_bytes:
        raise VoiceNoteError(
            413, "VOICE_NOTE_TOO_LARGE", f"The Messenger attachment exceeds the {max_bytes} byte limit."
        )
    served = normalize_content_type(str(response_headers.get("content-type") or ""))
    return audio, served if served.startswith("audio/") else "audio/mpeg"


async def transcribe(
    audio: bytes,
    *,
    content_type: str,
    api_key: str,
    model: str = "nova-3",
    language: str = "en",
    endpoint: str = DEEPGRAM_LISTEN_URL,
    transport: Callable[..., Any] | None = None,
) -> Transcript:
    """Pre-recorded transcription via Deepgram. Same model family as streaming.

    ``language`` is passed through rather than guessed: the app's language router
    already decides a locale per tenant, and a voice note must not silently
    transcribe Bengali as English.
    """
    key = (api_key or "").strip()
    if not key:
        raise VoiceNoteError(
            503,
            "VOICE_NOTE_STT_NOT_CONFIGURED",
            "Speech-to-text is not configured, so voice notes cannot be read.",
        )
    if not audio:
        raise VoiceNoteError(422, "VOICE_NOTE_EMPTY", "There is no audio to transcribe.")
    if not is_audio_content_type(content_type):
        raise VoiceNoteError(
            422,
            "VOICE_NOTE_NOT_AUDIO",
            f"'{content_type}' is not an audio content type.",
        )

    params = f"?model={model}&smart_format=true&language={language}"
    url = f"{endpoint.rstrip('/')}{params}"
    headers = {"Authorization": f"Token {key}", "Content-Type": content_type}

    if transport is not None:
        status_code, payload = await transport("POST", url, headers=headers, content=audio)
    else:
        import httpx

        async with httpx.AsyncClient(timeout=60.0) as client:
            response = await client.post(url, headers=headers, content=audio)
        status_code = response.status_code
        try:
            payload = response.json()
        except ValueError:
            payload = {}

    if status_code >= 400:
        raise VoiceNoteError(
            502,
            "VOICE_NOTE_STT_FAILED",
            f"Deepgram returned HTTP {status_code} for the voice note.",
        )
    return parse_transcript(payload, model=model, language=language)


def parse_transcript(
    payload: Mapping[str, Any] | Any, *, model: str, language: str
) -> Transcript:
    """Read Deepgram's pre-recorded response without trusting its shape.

    An empty transcript is a valid result (silence, music, a wrong language) and
    comes back as ``text=""`` rather than as an error.
    """
    alternatives: list[Any] = []
    if isinstance(payload, Mapping):
        results = payload.get("results")
        if isinstance(results, Mapping):
            channels = results.get("channels")
            if isinstance(channels, list) and channels:
                first = channels[0]
                if isinstance(first, Mapping):
                    found = first.get("alternatives")
                    if isinstance(found, list):
                        alternatives = found
    best = alternatives[0] if alternatives and isinstance(alternatives[0], Mapping) else {}
    text = str(best.get("transcript") or "").strip()
    raw_confidence = best.get("confidence")
    confidence: float | None
    try:
        confidence = float(raw_confidence) if raw_confidence is not None else None
    except (TypeError, ValueError):
        confidence = None
    return Transcript(
        text=text, provider="deepgram", model=model, language=language, confidence=confidence
    )


_EDGE_PUNCTUATION = " \t\r\n.,!?;:\u2026\"'‘’“”"


def normalise_spoken_keyword(text: str) -> str:
    """Trim the punctuation a transcriber adds, without changing the rule.

    Speech-to-text returns "Stop." where a person typed "STOP", and the compliance
    keywords are matched **exactly** on purpose — "please don't stop the music"
    must not opt somebody out. So only the edges are cleaned: leading and trailing
    punctuation and whitespace go, internal words stay, and the keyword classifier
    still sees a whole-token comparison.
    """
    return (text or "").strip().strip(_EDGE_PUNCTUATION)


def describe_failure(exc: VoiceNoteError) -> dict[str, Any]:
    """What the webhook may say out loud. Never includes the media URL or a key."""
    return {"code": exc.code, "message": exc.message}


def dumps_transcript(transcript: Transcript) -> str:
    """Stable JSON for the receipt row's metadata column."""
    return json.dumps(transcript.as_dict(), separators=(",", ":"), sort_keys=True)
