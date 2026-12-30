# File: app/agent/tts_cache.py — F2: the fixed-phrase audio cache
"""Cache the audio of *fixed* phrases so a repeated sentence is synthesised once.

Why this file exists
--------------------
Every call an agent places says the same handful of sentences: the idle
reminders, the goodbye, the "let me look that up" holding line. Each of them is
synthesised again for every call, at full price, through a network round trip
that sits directly in the caller's latency budget. The audio of a fixed sentence
is identical for a given (provider, voice, locale, model) tuple, so it can be
rendered once and replayed.

The one rule this module is built around
----------------------------------------
**Fixed phrases only. Never caller data.** That is not a comment, it is the
type system of the file: nothing can be written to the cache unless the exact
text is present in the registered phrase set (see :data:`FIXED_PHRASES`). The
cache computes its key from the text, so a key that was never registered cannot
be produced, and :meth:`PhraseAudioCache.put` raises instead of guessing. A
caller's name, phone number, appointment time or medical detail therefore has
no path into a file on disk that survives the call.

What it deliberately does *not* do
----------------------------------
* It does not capture audio from live traffic. Filling the cache happens
  through :meth:`PhraseAudioCache.warm` with a renderer that speaks to the
  provider's own API (see :class:`ElevenLabsPhraseRenderer`). Intercepting a
  live call's TTS stream would mean holding a caller's audio in memory to later
  confuse it with a fixed phrase; the whole point is that this file never holds
  caller audio at all.
* It does not claim a price saving it cannot measure. A cache hit never reaches
  the provider, so the provider sends no ``MetricsFrame`` and
  :mod:`app.agent.usage_tracker` records zero TTS characters — the billing
  numbers stay honest by construction rather than by a subtraction.

Key shape
---------
``sha256`` over the normalised text, and the directory carries the rest:
``<dir>/v1/<provider>/<voice>/<locale>/<model>/<hash>.pcm`` (plus a ``.json``
sidecar with the sample rate and creation time). Two different voices cannot
collide on one entry, deleting a directory is a valid "forget this voice", and a
cache built before a model change is not replayed after it — ``eleven_flash_v2``
and ``eleven_v3`` do not pronounce the same sentence identically.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
import re
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Awaitable, Callable, Iterable, Mapping

from pipecat.frames.frames import (
    Frame,
    OutputAudioRawFrame,
    TextFrame,
    TTSStartedFrame,
    TTSStoppedFrame,
    TTSSpeakFrame,
    TTSTextFrame,
)
from pipecat.processors.frame_processor import FrameDirection, FrameProcessor

from app.agent.errors import ProviderConfigurationError
from app.agent.idle_reminders import DEFAULT_GOODBYE_MESSAGE, DEFAULT_REMINDER_PROMPTS
from app.core.config import settings
from app.core.logging import log

#: Bumping this invalidates every entry on disk. Change it when the on-disk
#: shape changes, never to "free up space".
CACHE_VERSION = 1

#: Where entries live when the caller does not pass a directory.
DEFAULT_CACHE_DIR = "var/phrase-cache"

#: ElevenLabs' raw PCM output format (``pcm_24000``) — 24 kHz, mono, 16-bit LE.
#: Raw PCM is requested deliberately: decoding MP3 would need an audio library
#: and a resample, both of which are avoidable by asking for the sample rate the
#: telephony path already speaks.
DEFAULT_SAMPLE_RATE = 24000
DEFAULT_NUM_CHANNELS = 1

#: One phrase may not exceed this many bytes (~40 s of 24 kHz 16-bit mono).
#: A "fixed phrase" that takes longer than that is a script, not a phrase, and
#: belongs in a generated prompt, not a cache.
DEFAULT_MAX_BYTES_PER_PHRASE = 2_000_000

#: Thirty days. A cached sentence is not a security artifact, but a stale one is
#: still a liability if the voice behind the id is retuned, so it expires.
DEFAULT_TTL_SECONDS = 60 * 60 * 24 * 30

#: 20 ms of audio per frame — the frame size the rest of the pipeline uses.
DEFAULT_CHUNK_MS = 20

#: The phrases this module will cache without asking anyone. They are the
#: sentences the agent says verbatim, imported from the module that says them so
#: the two cannot drift apart.
FIXED_PHRASES: frozenset[str] = frozenset(
    {*DEFAULT_REMINDER_PROMPTS, DEFAULT_GOODBYE_MESSAGE}
)

_WHITESPACE = re.compile(r"\s+")
_UNSAFE_SLUG = re.compile(r"[^a-z0-9]+")


class NonCachablePhraseError(ValueError):
    """Raised when something that is not a registered fixed phrase is offered.

    This is the module's central guarantee failing loudly. It is a programming
    error (or an attempted policy bypass), never a runtime condition to swallow:
    the caller in question is a phrase that was computed from call data.
    """


class PhraseTooLargeError(ValueError):
    """Raised when a rendered phrase exceeds the per-phrase byte cap."""


class PhraseRenderError(RuntimeError):
    """Raised when the provider answered but did not return usable audio."""


def normalize_phrase(text: str) -> str:
    """The exact form that is registered, hashed and compared.

    Whitespace is collapsed because an LLM (or a prompt file) may wrap a
    sentence differently between turns while meaning the identical phrase; the
    words are what make the audio the same.
    """
    return _WHITESPACE.sub(" ", str(text or "")).strip()


def phrase_hash(text: str) -> str:
    """SHA-256 of the normalised phrase, truncated to 32 hex characters.

    128 bits of a cryptographic digest: a collision cannot be produced by an
    accident of wording, and truncation keeps the path comfortably short.
    """
    return hashlib.sha256(normalize_phrase(text).encode("utf-8")).hexdigest()[:32]


def _slug(value: str, *, fallback: str) -> str:
    """A filesystem-safe, collision-resistant directory name.

    The readable part helps an operator see whose voice a directory holds; the
    digest suffix means ``bn-BD`` and ``bn_BD`` cannot land in one folder.
    """
    raw = str(value or "").strip().lower()
    if not raw:
        return fallback
    readable = _UNSAFE_SLUG.sub("-", raw).strip("-")[:40] or fallback
    digest = hashlib.sha256(raw.encode("utf-8")).hexdigest()[:8]
    return f"{readable}-{digest}"


@dataclass(frozen=True)
class PhraseAudio:
    """One rendered fixed phrase, as PCM."""

    audio: bytes
    sample_rate: int = DEFAULT_SAMPLE_RATE
    num_channels: int = DEFAULT_NUM_CHANNELS
    text_hash: str = ""

    @property
    def duration_ms(self) -> int:
        """How long this audio plays, from the byte count alone."""
        frame_bytes = max(1, self.sample_rate * self.num_channels * 2)
        return int(round(len(self.audio) / frame_bytes * 1000))


class PhraseAudioCache:
    """Disk cache of rendered fixed phrases for one (provider, voice, locale, model).

    ``provider`` and ``voice`` are required identity, not decoration: a cache
    entry is only valid for the voice that produced it. ``locale`` keeps the
    Bengali and the English rendering of the same sentence apart even when the
    same voice id is reused across locales (Azure does exactly that).
    """

    def __init__(
        self,
        provider: str,
        voice: str,
        locale: str,
        *,
        model: str = "",
        directory: str | os.PathLike[str] | None = None,
        ttl_seconds: int | None = None,
        max_bytes_per_phrase: int | None = None,
        fixed_phrases: Iterable[str] | None = None,
        enabled: bool | None = None,
    ) -> None:
        if not str(provider or "").strip():
            raise ValueError("PhraseAudioCache needs a provider: entries are never provider-agnostic")
        self.provider = str(provider).strip()
        self.voice = str(voice or "").strip()
        self.locale = str(locale or "").strip()
        self.model = str(model or "").strip()
        self.directory = str(
            directory if directory is not None else getattr(settings, "phrase_cache_dir", DEFAULT_CACHE_DIR)
        )
        self.ttl_seconds = int(
            ttl_seconds
            if ttl_seconds is not None
            else getattr(settings, "phrase_cache_ttl_seconds", DEFAULT_TTL_SECONDS)
        )
        self.max_bytes_per_phrase = int(
            max_bytes_per_phrase
            if max_bytes_per_phrase is not None
            else getattr(settings, "phrase_cache_max_bytes_per_phrase", DEFAULT_MAX_BYTES_PER_PHRASE)
        )
        self.enabled = bool(
            enabled
            if enabled is not None
            else getattr(settings, "phrase_cache_enabled", True)
        )
        self._fixed = frozenset(normalize_phrase(item) for item in (fixed_phrases or FIXED_PHRASES))
        self._hits = 0
        self._misses = 0
        self._bytes_served = 0
        self._refused = 0

    # ----------------------------------------------------------- identity ---

    @property
    def cache_root(self) -> Path:
        """The directory this instance owns. Nothing outside it is ever read."""
        return (
            Path(self.directory)
            / f"v{CACHE_VERSION}"
            / _slug(self.provider, fallback="provider")
            / _slug(self.voice, fallback="voice")
            / _slug(self.locale, fallback="locale")
            / _slug(self.model, fallback="model")
        )

    def is_fixed_phrase(self, text: str) -> bool:
        """Whether ``text`` is one of the registered sentences, verbatim.

        Case-sensitive on purpose: the registry is a closed set of literal
        strings, and a fuzzy match is how a caller's sentence would eventually
        slip through.
        """
        return normalize_phrase(text) in self._fixed

    def key(self, text: str) -> str | None:
        """The cache key for ``text``, or ``None`` when it must not be cached."""
        if not self.enabled or not self.is_fixed_phrase(text):
            return None
        return phrase_hash(text)

    def path_for(self, text: str) -> Path | None:
        """The audio path for ``text``, or ``None`` when it must not be cached."""
        key = self.key(text)
        return None if key is None else self.cache_root / f"{key}.pcm"

    def meta_path_for(self, text: str) -> Path | None:
        path = self.path_for(text)
        return None if path is None else path.with_suffix(".json")

    # -------------------------------------------------------------- cache ---

    async def get(self, text: str) -> PhraseAudio | None:
        """Return the cached audio for a fixed phrase, or ``None``.

        Every refusal path is counted, so "the cache never helps" is visible in
        :meth:`stats` instead of being felt.
        """
        path = self.path_for(text)
        if path is None:
            self._refused += 1
            return None
        audio = await asyncio.to_thread(self._read_entry, path)
        if audio is None:
            self._misses += 1
            return None
        self._hits += 1
        self._bytes_served += len(audio.audio)
        return audio

    async def put(
        self,
        text: str,
        audio: bytes,
        *,
        sample_rate: int = DEFAULT_SAMPLE_RATE,
        num_channels: int = DEFAULT_NUM_CHANNELS,
    ) -> PhraseAudio:
        """Store the rendered audio for a fixed phrase.

        Raises :class:`NonCachablePhraseError` if ``text`` is not registered —
        the one thing this class must never do is write caller data to disk.
        """
        path = self.path_for(text)
        if path is None:
            raise NonCachablePhraseError(
                "refusing to cache text that is not a registered fixed phrase"
            )
        if not audio:
            raise PhraseRenderError("refusing to cache empty audio")
        if len(audio) > self.max_bytes_per_phrase:
            raise PhraseTooLargeError(
                f"rendered phrase is {len(audio)} bytes, over the {self.max_bytes_per_phrase} byte cap"
            )
        entry = PhraseAudio(
            audio=bytes(audio),
            sample_rate=int(sample_rate),
            num_channels=int(num_channels),
            text_hash=path.stem,
        )
        await asyncio.to_thread(self._write_entry, path, entry)
        log.info(
            "phrase_cache.stored",
            provider=self.provider,
            voice=self.voice,
            locale=self.locale,
            bytes=len(entry.audio),
            duration_ms=entry.duration_ms,
        )
        return entry

    def _read_entry(self, path: Path) -> PhraseAudio | None:
        meta_path = path.with_suffix(".json")
        try:
            raw = path.read_bytes()
            meta = json.loads(meta_path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return None
        except (OSError, ValueError) as exc:  # a half-written entry is a miss, not a crash
            log.warning("phrase_cache.unreadable_entry", error_type=type(exc).__name__)
            return None
        if not raw:
            return None
        created_at = float(meta.get("created_at") or 0.0)
        if self.ttl_seconds > 0 and created_at and (time.time() - created_at) > self.ttl_seconds:
            # Expired: report a miss and let `warm()` overwrite it. Deleting here
            # would race a concurrent reader for no benefit.
            return None
        return PhraseAudio(
            audio=raw,
            sample_rate=int(meta.get("sample_rate") or DEFAULT_SAMPLE_RATE),
            num_channels=int(meta.get("num_channels") or DEFAULT_NUM_CHANNELS),
            text_hash=path.stem,
        )

    def _write_entry(self, path: Path, entry: PhraseAudio) -> None:
        """Write audio then metadata, each via a temporary file and a rename.

        Order matters: a reader that finds a ``.pcm`` without its ``.json``
        treats it as a miss, so a crash between the two writes costs one render
        rather than producing audio with a guessed sample rate.
        """
        path.parent.mkdir(parents=True, exist_ok=True)
        audio_tmp = path.with_name(f"{path.name}.{os.getpid()}.tmp")
        audio_tmp.write_bytes(entry.audio)
        os.replace(audio_tmp, path)
        meta_tmp = path.with_suffix(f".json.{os.getpid()}.tmp")
        meta_tmp.write_text(
            json.dumps(
                {
                    "version": CACHE_VERSION,
                    "provider": self.provider,
                    "voice": self.voice,
                    "locale": self.locale,
                    "model": self.model,
                    "sample_rate": entry.sample_rate,
                    "num_channels": entry.num_channels,
                    "bytes": len(entry.audio),
                    "created_at": time.time(),
                },
                sort_keys=True,
            ),
            encoding="utf-8",
        )
        os.replace(meta_tmp, path.with_suffix(".json"))

    # --------------------------------------------------------------- warm ---

    async def warm(
        self,
        render: Callable[[str], Awaitable[PhraseAudio]],
        *,
        texts: Iterable[str] | None = None,
    ) -> dict[str, Any]:
        """Render and store every registered phrase that is not cached yet.

        ``render`` is injected rather than imported so this stays a pure
        orchestration step: the tests fill the cache with a fake provider, and
        production passes :meth:`ElevenLabsPhraseRenderer.render`.
        """
        wanted = [normalize_phrase(t) for t in (texts if texts is not None else sorted(self._fixed))]
        rendered: list[str] = []
        skipped: list[str] = []
        failed: list[str] = []
        for text in wanted:
            if not text:
                continue
            if self.key(text) is None:
                skipped.append(text[:40])
                continue
            if await self.get(text) is not None:
                continue
            try:
                entry = await render(text)
                await self.put(
                    text,
                    entry.audio,
                    sample_rate=entry.sample_rate,
                    num_channels=entry.num_channels,
                )
            except (PhraseRenderError, PhraseTooLargeError, NonCachablePhraseError) as exc:
                # One bad phrase must not block the other eleven: report it and
                # keep going, because the alternative is no cache at all.
                log.warning(
                    "phrase_cache.render_failed",
                    provider=self.provider,
                    voice=self.voice,
                    error_type=type(exc).__name__,
                )
                failed.append(text[:40])
                continue
            rendered.append(text[:40])
        report = {
            "provider": self.provider,
            "voice": self.voice,
            "locale": self.locale,
            "model": self.model,
            "rendered": len(rendered),
            "skipped": len(skipped),
            "failed": len(failed),
            "cache_dir": str(self.cache_root),
        }
        log.info("phrase_cache.warmed", **report)
        return report

    # -------------------------------------------------------------- misc ---

    def stats(self) -> dict[str, Any]:
        """Counters for logs and tests. No phrase text ever appears here."""
        return {
            "provider": self.provider,
            "voice": self.voice,
            "locale": self.locale,
            "model": self.model,
            "enabled": self.enabled,
            "hits": self._hits,
            "misses": self._misses,
            "refused": self._refused,
            "bytes_served": self._bytes_served,
            "registered_phrases": len(self._fixed),
        }

    def clear(self) -> int:
        """Delete every entry this instance owns. Returns how many were removed."""
        root = self.cache_root
        if not root.exists():
            return 0
        removed = 0
        for entry in sorted(root.iterdir()):
            if entry.is_file():
                entry.unlink(missing_ok=True)
                removed += 1
        return removed


class ElevenLabsPhraseRenderer:
    """Render one fixed phrase through ElevenLabs' documented TTS endpoint.

    ``POST /v1/text-to-speech/{voice_id}`` with ``output_format=pcm_24000``
    returns raw PCM, so the bytes drop straight into an
    ``OutputAudioRawFrame`` — no decoder, no resampler, no ffmpeg.
    """

    def __init__(
        self,
        api_key: str | None = None,
        *,
        base_url: str = "https://api.elevenlabs.io",
        model: str = "",
        timeout: float = 20.0,
        client: Any | None = None,
    ) -> None:
        self.api_key = (api_key if api_key is not None else getattr(settings, "elevenlabs_api_key", "")) or ""
        self.base_url = base_url.rstrip("/")
        self.model = model
        self.timeout = float(timeout)
        self._client = client

    async def render(self, text: str, *, voice: str = "", model: str = "") -> PhraseAudio:
        """Render ``text`` and return its PCM.

        A missing key fails here, before a request is built, with the typed
        error the rest of the codebase uses for unconfigured providers.
        """
        if not self.api_key:
            raise ProviderConfigurationError("ELEVENLABS_API_KEY is not configured")
        if not text.strip():
            raise PhraseRenderError("refusing to render an empty phrase")
        voice_id = str(voice or "").strip()
        if not voice_id:
            raise PhraseRenderError("refusing to render without a voice id")
        model_id = str(model or self.model or "").strip()
        payload: dict[str, Any] = {"text": text}
        if model_id:
            payload["model_id"] = model_id
        url = f"{self.base_url}/v1/text-to-speech/{voice_id}"
        params = {"output_format": "pcm_24000"}
        headers = {"xi-api-key": self.api_key, "accept": "audio/pcm"}
        client = self._client
        close = False
        if client is None:
            import httpx

            client = httpx.AsyncClient(timeout=self.timeout)
            close = True
        try:
            response = await client.post(url, params=params, headers=headers, json=payload)
        finally:
            if close:
                await client.aclose()
        status = int(getattr(response, "status_code", 0))
        if status != 200:
            raise PhraseRenderError(f"ElevenLabs returned HTTP {status} for the phrase request")
        audio = bytes(getattr(response, "content", b"") or b"")
        if not audio:
            raise PhraseRenderError("ElevenLabs returned an empty body")
        return PhraseAudio(audio=audio, sample_rate=DEFAULT_SAMPLE_RATE)


class PhraseCacheProcessor(FrameProcessor):
    """Serve a fixed phrase from disk instead of paying the provider for it.

    Placed immediately before the TTS service. On a hit the text frame is
    consumed and the cached PCM is pushed downstream wrapped in the frames the
    TTS service would have pushed (``TTSStartedFrame`` … ``TTSTextFrame`` …
    ``TTSStoppedFrame``), so the transcript still records what the caller heard
    and the pipeline's timing observers still see a complete utterance. On a
    miss — and for every non-registered text — the frame is forwarded untouched.
    """

    def __init__(
        self,
        cache: PhraseAudioCache,
        *,
        chunk_ms: int = DEFAULT_CHUNK_MS,
        **kwargs: Any,
    ) -> None:
        super().__init__(**kwargs)
        self._cache = cache
        self._chunk_ms = max(1, int(chunk_ms))
        self.served = 0
        self.forwarded = 0

    # The phrase a frame carries, if it is the kind of frame TTS would speak.
    @staticmethod
    def _spoken_text(frame: Frame) -> str | None:
        # `TTSTextFrame` subclasses `TextFrame`: it is already-synthesised text
        # coming back through the graph, never something to look up again.
        if isinstance(frame, TTSTextFrame):
            return None
        if isinstance(frame, TTSSpeakFrame):
            return str(getattr(frame, "text", "") or "")
        if isinstance(frame, TextFrame) and not getattr(frame, "skip_tts", False):
            return str(getattr(frame, "text", "") or "")
        return None

    def _chunk(self, audio: PhraseAudio) -> list[bytes]:
        frame_bytes = audio.sample_rate * audio.num_channels * 2
        size = max(2, int(frame_bytes * self._chunk_ms / 1000))
        return [audio.audio[i : i + size] for i in range(0, len(audio.audio), size)]

    async def process_frame(
        self,
        frame: Frame,
        direction: FrameDirection = FrameDirection.DOWNSTREAM,
    ) -> None:
        await super().process_frame(frame, direction)
        text = self._spoken_text(frame) if self._cache.enabled else None
        if not text:
            self.forwarded += 1
            await self.push_frame(frame, direction)
            return
        audio = await self._cache.get(text)
        if audio is None:
            self.forwarded += 1
            await self.push_frame(frame, direction)
            return
        self.served += 1
        await self.push_frame(TTSStartedFrame(), direction)
        for piece in self._chunk(audio):
            await self.push_frame(
                OutputAudioRawFrame(
                    audio=piece,
                    sample_rate=audio.sample_rate,
                    num_channels=audio.num_channels,
                ),
                direction,
            )
        await self.push_frame(TTSTextFrame(text=text), direction)
        await self.push_frame(TTSStoppedFrame(), direction)
        log.info(
            "phrase_cache.served",
            provider=self._cache.provider,
            voice=self._cache.voice,
            locale=self._cache.locale,
            duration_ms=audio.duration_ms,
        )


def build_phrase_cache(runtime_cfg: Any, *, tenant: Any = None) -> PhraseAudioCache | None:
    """Build the cache for a live call from the resolved runtime config.

    Returns ``None`` when caching is switched off, so the pipeline can add the
    processor conditionally without a second settings read.
    """
    if not bool(getattr(settings, "phrase_cache_enabled", True)):
        return None
    provider = str(
        getattr(runtime_cfg, "tts_provider", "") or getattr(settings, "tts_provider", "") or ""
    ).strip()
    if not provider:
        return None
    return PhraseAudioCache(
        provider=provider,
        voice=str(getattr(runtime_cfg, "voice_id", "") or ""),
        locale=str(
            getattr(runtime_cfg, "language", "")
            or getattr(tenant, "language", "", )
            or ""
        ),
        model=str(getattr(runtime_cfg, "tts_model", "") or ""),
    )


def cache_report(cache: PhraseAudioCache | None, processor: PhraseCacheProcessor | None) -> Mapping[str, Any]:
    """A single log-safe summary of the call's cache behaviour (no text, no PII)."""
    report: dict[str, Any] = {"enabled": bool(cache and cache.enabled)}
    if cache is not None:
        report.update(cache.stats())
    if processor is not None:
        report["served"] = processor.served
        report["forwarded"] = processor.forwarded
    return report
