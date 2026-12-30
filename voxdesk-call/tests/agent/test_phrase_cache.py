"""F2: `PhraseAudioCache` — fixed phrases are bought once, caller data never.

The assertions here are the ones that would let this feature hurt a customer if
they were wrong, so they are written as refusals rather than as happy paths:

* anything that is not a registered fixed sentence **cannot be stored** — the
  cache raises instead of quietly writing a caller's appointment time to disk;
* a cache entry belongs to exactly one (provider, voice, locale, model), so a
  voice change cannot replay another voice's audio;
* a hit pushes **no** usage metrics, which is what keeps the billing numbers
  honest when the provider was never called;
* a miss — and every non-registered text — is forwarded byte-for-byte, so the
  cache can never swallow a sentence the agent needs to say.

The renderer is exercised against a local HTTP server that speaks the real
ElevenLabs endpoint shape. No real provider, no credentials, no network.
"""

from __future__ import annotations

import asyncio
import json
import os
from pathlib import Path

import pytest
from pipecat.frames.frames import (
    MetricsFrame,
    OutputAudioRawFrame,
    TextFrame,
    TTSSpeakFrame,
    TTSTextFrame,
)

from app.agent import tts_cache
from app.agent.errors import ProviderConfigurationError
from app.agent.tts_cache import (
    FIXED_PHRASES,
    ElevenLabsPhraseRenderer,
    NonCachablePhraseError,
    PhraseAudio,
    PhraseAudioCache,
    PhraseCacheProcessor,
    PhraseRenderError,
    PhraseTooLargeError,
    build_phrase_cache,
    cache_report,
    normalize_phrase,
    phrase_hash,
)
from app.core.config import settings

FIXED = sorted(FIXED_PHRASES)[0]
#: Shaped like a real thing an agent says to a real person — and exactly what
#: this module must refuse to cache.
CALLER_DATA = "Your appointment with Dr. Rahman is on 14 March at 4:15pm, PIN 2291."
#: 200 ms of 24 kHz 16-bit mono silence-ish PCM.
PCM = b"\x01\x00" * 2400


def make_cache(tmp_path: Path, **kwargs) -> PhraseAudioCache:
    params = {
        "provider": "elevenlabs",
        "voice": "voice-1",
        "locale": "en-US",
        "model": "eleven_flash_v2",
        "directory": str(tmp_path),
    }
    params.update(kwargs)
    return PhraseAudioCache(**params)


# --------------------------------------------------------------------------- #
# the one rule: fixed phrases only, never caller data
# --------------------------------------------------------------------------- #

async def test_only_a_registered_phrase_can_be_cached(tmp_path: Path):
    cache = make_cache(tmp_path)
    assert cache.is_fixed_phrase(FIXED) is True
    assert cache.is_fixed_phrase(CALLER_DATA) is False
    assert cache.path_for(CALLER_DATA) is None
    with pytest.raises(NonCachablePhraseError):
        await cache.put(CALLER_DATA, PCM)


async def test_caller_data_leaves_no_file_behind(tmp_path: Path):
    cache = make_cache(tmp_path)
    with pytest.raises(NonCachablePhraseError):
        await cache.put(CALLER_DATA, PCM)
    assert cache.path_for(FIXED) is not None
    assert not cache.cache_root.exists()


async def test_a_near_miss_of_a_fixed_phrase_is_not_a_fixed_phrase(tmp_path: Path):
    """The registry is a closed set of literals; "almost the same" is caller text."""
    cache = make_cache(tmp_path)
    with_different_words = FIXED.replace("I'm", "Im", 1) if "I'm" in FIXED else FIXED + " 4pm"
    if normalize_phrase(with_different_words) == normalize_phrase(FIXED):
        with_different_words = FIXED + " your reference is 99887"
    assert cache.is_fixed_phrase(with_different_words) is False
    with pytest.raises(NonCachablePhraseError):
        await cache.put(with_different_words, PCM)


async def test_whitespace_differences_are_the_same_phrase():
    spaced = "  " + FIXED.replace(" ", "  ", 2) + "\n"
    assert normalize_phrase(spaced) == normalize_phrase(FIXED)
    assert phrase_hash(spaced) == phrase_hash(FIXED)


# --------------------------------------------------------------------------- #
# identity: provider + voice + locale + model
# --------------------------------------------------------------------------- #

def test_the_key_is_the_identity_of_the_voice_not_just_the_text(tmp_path: Path):
    base = make_cache(tmp_path)
    other_voice = make_cache(tmp_path, voice="voice-2")
    other_provider = make_cache(tmp_path, provider="azure")
    other_locale = make_cache(tmp_path, locale="bn-BD")
    other_model = make_cache(tmp_path, model="eleven_v3")
    keys = {
        base.path_for(FIXED),
        other_voice.path_for(FIXED),
        other_provider.path_for(FIXED),
        other_locale.path_for(FIXED),
        other_model.path_for(FIXED),
    }
    assert len(keys) == 5
    assert base.path_for(FIXED) == make_cache(tmp_path).path_for(FIXED)


async def test_one_voice_cannot_reuse_anothers_audio(tmp_path: Path):
    first = make_cache(tmp_path)
    await first.put(FIXED, PCM)
    second = make_cache(tmp_path, voice="voice-2")
    assert await second.get(FIXED) is None
    assert await first.get(FIXED) is not None


def test_similar_voice_ids_do_not_share_a_directory(tmp_path: Path):
    assert (
        make_cache(tmp_path, voice="bn-BD-NabanitaNeural").cache_root
        != make_cache(tmp_path, voice="bn_BD_NabanitaNeural").cache_root
    )


def test_a_provider_is_required(tmp_path: Path):
    with pytest.raises(ValueError):
        PhraseAudioCache(provider="", voice="voice-1", locale="en-US", directory=str(tmp_path))


# --------------------------------------------------------------------------- #
# storage behaviour
# --------------------------------------------------------------------------- #

async def test_a_stored_phrase_comes_back_intact(tmp_path: Path):
    cache = make_cache(tmp_path)
    assert await cache.get(FIXED) is None
    await cache.put(FIXED, PCM)
    entry = await cache.get(FIXED)
    assert entry is not None
    assert entry.audio == PCM
    assert entry.sample_rate == tts_cache.DEFAULT_SAMPLE_RATE
    assert entry.num_channels == 1
    stats = cache.stats()
    assert stats["misses"] == 1
    assert stats["hits"] == 1
    assert stats["bytes_served"] == len(PCM)


async def test_an_entry_written_before_its_metadata_is_a_miss_not_a_guess(tmp_path: Path):
    """A crash between the two writes must cost one render, not a wrong sample rate."""
    cache = make_cache(tmp_path)
    path = cache.path_for(FIXED)
    assert path is not None
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(PCM)
    assert await cache.get(FIXED) is None


async def test_an_expired_entry_is_not_served(tmp_path: Path):
    cache = make_cache(tmp_path, ttl_seconds=60)
    await cache.put(FIXED, PCM)
    meta_path = cache.meta_path_for(FIXED)
    assert meta_path is not None
    meta = json.loads(meta_path.read_text(encoding="utf-8"))
    meta["created_at"] = 1.0  # 1970: unambiguously stale
    meta_path.write_text(json.dumps(meta), encoding="utf-8")
    assert await cache.get(FIXED) is None
    assert cache.stats()["misses"] == 1


async def test_an_empty_render_is_refused(tmp_path: Path):
    cache = make_cache(tmp_path)
    with pytest.raises(PhraseRenderError):
        await cache.put(FIXED, b"")


async def test_an_oversized_render_is_refused(tmp_path: Path):
    cache = make_cache(tmp_path, max_bytes_per_phrase=100)
    with pytest.raises(PhraseTooLargeError):
        await cache.put(FIXED, b"\x00" * 200)
    assert not cache.cache_root.exists()


async def test_writing_leaves_no_temporary_file_behind(tmp_path: Path):
    cache = make_cache(tmp_path)
    await cache.put(FIXED, PCM)
    names = sorted(p.name for p in cache.cache_root.iterdir())
    assert names == [f"{phrase_hash(FIXED)}.json", f"{phrase_hash(FIXED)}.pcm"]


async def test_clear_removes_only_this_instances_entries(tmp_path: Path):
    mine = make_cache(tmp_path)
    theirs = make_cache(tmp_path, voice="voice-2")
    await mine.put(FIXED, PCM)
    await theirs.put(FIXED, PCM)
    assert mine.clear() == 2
    assert await mine.get(FIXED) is None
    assert await theirs.get(FIXED) is not None


def test_the_cache_directory_is_under_the_configured_root(tmp_path: Path):
    cache = make_cache(tmp_path)
    assert str(cache.cache_root).startswith(str(tmp_path))
    assert cache.cache_root.name != "provider"  # the model slug is the leaf


def test_stats_contain_no_phrase_text(tmp_path: Path):
    blob = json.dumps(make_cache(tmp_path).stats())
    assert FIXED[:20] not in blob
    assert CALLER_DATA[:20] not in blob


# --------------------------------------------------------------------------- #
# warm(): fill the cache with a renderer, once
# --------------------------------------------------------------------------- #

async def test_warm_renders_only_what_is_missing(tmp_path: Path):
    cache = make_cache(tmp_path)
    calls: list[str] = []

    async def render(text: str) -> PhraseAudio:
        calls.append(text)
        return PhraseAudio(audio=PCM)

    first = await cache.warm(render)
    assert first["rendered"] == len(FIXED_PHRASES)
    assert first["failed"] == 0
    assert len(calls) == len(FIXED_PHRASES)

    second = await cache.warm(render)
    assert second["rendered"] == 0
    assert len(calls) == len(FIXED_PHRASES)      # nothing re-rendered
    assert await cache.get(FIXED) is not None


async def test_warm_reports_a_failure_without_stopping(tmp_path: Path):
    cache = make_cache(tmp_path)

    async def render(text: str) -> PhraseAudio:
        if text == FIXED:
            raise PhraseRenderError("provider said no")
        return PhraseAudio(audio=PCM)

    report = await cache.warm(render)
    assert report["failed"] == 1
    assert report["rendered"] == len(FIXED_PHRASES) - 1


async def test_warm_skips_texts_it_may_not_cache(tmp_path: Path):
    cache = make_cache(tmp_path)

    async def render(text: str) -> PhraseAudio:      # pragma: no cover - must not run
        raise AssertionError("warm() must not render caller data")

    report = await cache.warm(render, texts=[CALLER_DATA])
    assert report["skipped"] == 1
    assert report["rendered"] == 0


# --------------------------------------------------------------------------- #
# the renderer speaks the documented endpoint
# --------------------------------------------------------------------------- #

class _FakeElevenLabs:
    """A one-shot HTTP/1.1 responder shaped like the real TTS endpoint."""

    def __init__(self, *, status: int = 200, payload: bytes = PCM) -> None:
        self.status = status
        self.payload = payload
        self.request: dict[str, object] = {}
        self._server: asyncio.AbstractServer | None = None
        self.base_url = ""

    async def __aenter__(self) -> "_FakeElevenLabs":
        async def handle(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
            request_line = (await reader.readline()).decode("latin-1").strip()
            headers: dict[str, str] = {}
            while True:
                line = await reader.readline()
                if line in (b"\r\n", b"\n", b""):
                    break
                name, _, value = line.decode("latin-1").partition(":")
                headers[name.strip().lower()] = value.strip()
            length = int(headers.get("content-length") or 0)
            body = await reader.readexactly(length) if length else b""
            self.request = {"line": request_line, "headers": headers, "body": body}
            if self.status == 200:
                head = (
                    "HTTP/1.1 200 OK\r\n"
                    "Content-Type: audio/pcm\r\n"
                    f"Content-Length: {len(self.payload)}\r\n"
                    "Connection: close\r\n\r\n"
                )
                writer.write(head.encode("latin-1") + self.payload)
            else:
                writer.write(
                    f"HTTP/1.1 {self.status} Unauthorized\r\nContent-Length: 0\r\n"
                    "Connection: close\r\n\r\n".encode("latin-1")
                )
            await writer.drain()
            writer.close()

        self._server = await asyncio.start_server(handle, "127.0.0.1", 0)
        port = self._server.sockets[0].getsockname()[1]
        self.base_url = f"http://127.0.0.1:{port}"
        return self

    async def __aexit__(self, *exc: object) -> None:
        if self._server is not None:
            self._server.close()
            await self._server.wait_closed()


async def test_the_renderer_calls_the_documented_tts_endpoint():
    async with _FakeElevenLabs() as fake:
        renderer = ElevenLabsPhraseRenderer("test-key", base_url=fake.base_url)
        entry = await renderer.render(FIXED, voice="voice-1", model="eleven_flash_v2")
    assert entry.audio == PCM
    assert entry.sample_rate == tts_cache.DEFAULT_SAMPLE_RATE
    assert fake.request["line"] == "POST /v1/text-to-speech/voice-1?output_format=pcm_24000 HTTP/1.1"
    headers = fake.request["headers"]
    assert headers["xi-api-key"] == "test-key"
    body = json.loads(fake.request["body"])
    assert body["text"] == FIXED
    assert body["model_id"] == "eleven_flash_v2"


async def test_the_renderer_refuses_without_a_key():
    renderer = ElevenLabsPhraseRenderer("")
    with pytest.raises(ProviderConfigurationError):
        await renderer.render(FIXED, voice="voice-1")


async def test_the_renderer_needs_a_voice():
    renderer = ElevenLabsPhraseRenderer("test-key")
    with pytest.raises(PhraseRenderError):
        await renderer.render(FIXED, voice="")


async def test_a_provider_error_status_is_not_a_cached_phrase():
    async with _FakeElevenLabs(status=401) as fake:
        renderer = ElevenLabsPhraseRenderer("test-key", base_url=fake.base_url)
        with pytest.raises(PhraseRenderError):
            await renderer.render(FIXED, voice="voice-1")


async def test_an_empty_body_is_not_a_cached_phrase():
    async with _FakeElevenLabs(payload=b"") as fake:
        renderer = ElevenLabsPhraseRenderer("test-key", base_url=fake.base_url)
        with pytest.raises(PhraseRenderError):
            await renderer.render(FIXED, voice="voice-1")


async def test_warm_against_the_fake_provider_fills_the_cache(tmp_path: Path):
    async with _FakeElevenLabs() as fake:
        renderer = ElevenLabsPhraseRenderer("test-key", base_url=fake.base_url)
        cache = make_cache(tmp_path)

        async def render(text: str) -> PhraseAudio:
            return await renderer.render(text, voice=cache.voice, model=cache.model)

        report = await cache.warm(render)
        assert report["rendered"] == len(FIXED_PHRASES)
        entry = await cache.get(FIXED)
        assert entry is not None and entry.audio == PCM


# --------------------------------------------------------------------------- #
# the processor in the pipeline
# --------------------------------------------------------------------------- #

async def run_processor(processor: PhraseCacheProcessor, frame: object) -> list:
    pushed: list = []

    async def capture(item: object, direction: object = None) -> None:
        pushed.append(item)

    processor.push_frame = capture  # type: ignore[method-assign]
    await processor.process_frame(frame, None)  # type: ignore[arg-type]
    return pushed


async def test_a_cache_hit_replaces_the_text_with_audio(tmp_path: Path):
    cache = make_cache(tmp_path)
    await cache.put(FIXED, PCM)
    processor = PhraseCacheProcessor(cache)
    pushed = await run_processor(processor, TextFrame(text=FIXED))

    assert [type(f).__name__ for f in pushed] == (
        ["TTSStartedFrame"] + ["OutputAudioRawFrame"] * len(pushed[1:-2]) + ["TTSTextFrame", "TTSStoppedFrame"]
    )
    assert not any(isinstance(f, TextFrame) and not isinstance(f, TTSTextFrame) for f in pushed)
    audio = b"".join(f.audio for f in pushed if isinstance(f, OutputAudioRawFrame))
    assert audio == PCM
    spoken = [f for f in pushed if isinstance(f, TTSTextFrame)]
    assert spoken[0].text == FIXED            # the transcript still knows what was said
    assert processor.served == 1


async def test_audio_is_pushed_in_small_chunks(tmp_path: Path):
    cache = make_cache(tmp_path)
    await cache.put(FIXED, b"\x00\x01" * 24000)   # one second at 24 kHz mono
    processor = PhraseCacheProcessor(cache)
    pushed = await run_processor(processor, TextFrame(text=FIXED))
    chunks = [f for f in pushed if isinstance(f, OutputAudioRawFrame)]
    assert len(chunks) == 50                      # 20 ms each
    assert all(len(chunk.audio) == 960 for chunk in chunks)


async def test_a_miss_forwards_the_text_frame_untouched(tmp_path: Path):
    cache = make_cache(tmp_path)
    processor = PhraseCacheProcessor(cache)
    frame = TextFrame(text=FIXED)
    pushed = await run_processor(processor, frame)
    assert pushed == [frame]
    assert processor.forwarded == 1


async def test_caller_speech_is_never_served_from_cache(tmp_path: Path):
    cache = make_cache(tmp_path)
    await cache.put(FIXED, PCM)
    processor = PhraseCacheProcessor(cache)
    frame = TextFrame(text=CALLER_DATA)
    pushed = await run_processor(processor, frame)
    assert pushed == [frame]
    assert processor.served == 0


async def test_a_tts_speak_frame_is_served(tmp_path: Path):
    """The idle reminder speaks through `TTSSpeakFrame`; that is the whole point."""
    cache = make_cache(tmp_path)
    await cache.put(FIXED, PCM)
    processor = PhraseCacheProcessor(cache)
    pushed = await run_processor(processor, TTSSpeakFrame(text=FIXED))
    assert any(isinstance(f, OutputAudioRawFrame) for f in pushed)
    assert processor.served == 1


async def test_already_synthesised_text_is_not_looked_up(tmp_path: Path):
    cache = make_cache(tmp_path)
    await cache.put(FIXED, PCM)
    processor = PhraseCacheProcessor(cache)
    frame = TTSTextFrame(text=FIXED)
    pushed = await run_processor(processor, frame)
    assert pushed == [frame]


async def test_a_cache_hit_bills_nothing(tmp_path: Path):
    """No provider call means no `MetricsFrame`, which is how characters stay honest."""
    cache = make_cache(tmp_path)
    await cache.put(FIXED, PCM)
    processor = PhraseCacheProcessor(cache)
    pushed = await run_processor(processor, TextFrame(text=FIXED))
    assert not any(isinstance(f, MetricsFrame) for f in pushed)


async def test_a_disabled_cache_forwards_everything(tmp_path: Path):
    cache = make_cache(tmp_path, enabled=False)
    await PhraseAudioCache(
        provider="elevenlabs",
        voice="voice-1",
        locale="en-US",
        model="eleven_flash_v2",
        directory=str(tmp_path),
    ).put(FIXED, PCM)
    frame = TextFrame(text=FIXED)
    pushed = await run_processor(PhraseCacheProcessor(cache), frame)
    assert pushed == [frame]


# --------------------------------------------------------------------------- #
# wiring helpers
# --------------------------------------------------------------------------- #

def test_build_phrase_cache_reads_the_runtime_identity(monkeypatch, tmp_path: Path):
    monkeypatch.setattr(settings, "phrase_cache_enabled", True, raising=False)
    monkeypatch.setattr(settings, "phrase_cache_dir", str(tmp_path), raising=False)

    class Runtime:
        tts_provider = "azure"
        tts_model = "bn-BD-NabanitaNeural"
        voice_id = "bn-BD-NabanitaNeural"
        language = "bn-BD"

    cache = build_phrase_cache(Runtime())
    assert cache is not None
    assert (cache.provider, cache.voice, cache.locale, cache.model) == (
        "azure",
        "bn-BD-NabanitaNeural",
        "bn-BD",
        "bn-BD-NabanitaNeural",
    )
    assert str(cache.cache_root).startswith(str(tmp_path))


def test_build_phrase_cache_honours_the_switch(monkeypatch):
    monkeypatch.setattr(settings, "phrase_cache_enabled", False, raising=False)

    class Runtime:
        tts_provider = "elevenlabs"

    assert build_phrase_cache(Runtime()) is None


def test_build_phrase_cache_without_a_provider(monkeypatch):
    monkeypatch.setattr(settings, "phrase_cache_enabled", True, raising=False)
    monkeypatch.setattr(settings, "tts_provider", "", raising=False)

    class Runtime:
        tts_provider = ""

    assert build_phrase_cache(Runtime()) is None


async def test_cache_report_is_log_safe(tmp_path: Path):
    cache = make_cache(tmp_path)
    await cache.put(FIXED, PCM)
    processor = PhraseCacheProcessor(cache)
    await run_processor(processor, TextFrame(text=FIXED))
    report = cache_report(cache, processor)
    assert report["hits"] == 1
    assert report["served"] == 1
    blob = json.dumps(report)
    assert FIXED[:20] not in blob
    assert CALLER_DATA[:20] not in blob


def test_cache_report_without_a_cache():
    assert cache_report(None, None) == {"enabled": False}


def test_the_default_directory_is_not_in_the_repository_root_tree():
    """`var/` is gitignored; a cache written into `app/` would be a tracked artifact."""
    assert os.path.normpath(settings.phrase_cache_dir).startswith("var")
