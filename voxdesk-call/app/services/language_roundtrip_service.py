"""TTS -> STT language round-trip checks (P31).

The default runner drives the real Pipecat service classes returned by the P30
builders.  Network methods are separate seams so tests can replace only the
network with deterministic audio/transcript fixtures; the comparison and
result accounting remain the real service code.  A constructor or an injected
fake never sets ``live_provider_call`` to true.
"""
from __future__ import annotations

import asyncio
import base64
import io
import re
import unicodedata
import wave
from difflib import SequenceMatcher
from typing import Any, Callable, Mapping

from app.core.config import settings
from app.core.safety_phrases import sample_sentence
from app.services.language_catalog_service import (
    LanguageRoutingError,
    canonical_language_code,
    canonical_locale_code,
    record_roundtrip_result,
    route_for_language,
)


class RoundtripError(RuntimeError):
    """A round-trip could not produce a comparable audio/transcript pair."""


class PipecatRoundtripRunner:
    """Run one real provider round trip, or override only its network seams."""

    live_provider_call = True

    def __init__(
        self,
        *,
        language: str,
        tts_provider: str,
        stt_provider: str,
        voice_id: str | None = None,
        tts_model: str | None = None,
        stt_model: str | None = None,
        tts_language: str | None = None,
        stt_language: str | None = None,
        sample_rate: int = 16000,
        configured_settings: Any = settings,
        timeout_s: float = 90.0,
    ) -> None:
        self.language = language
        self.tts_provider = tts_provider
        self.stt_provider = stt_provider
        self.voice_id = voice_id
        self.tts_model = tts_model
        self.stt_model = stt_model
        self.tts_language = tts_language
        self.stt_language = stt_language
        self.sample_rate = sample_rate
        self.configured_settings = configured_settings
        self.timeout_s = float(timeout_s)
        self._service_task_managers: dict[int, Any] = {}
        # A constructor can fail before any provider request.  Only the actual
        # synthesis/transcription operation marks a call as attempted.
        self.live_provider_call = False

    async def _start(self, service: Any) -> None:
        """Start a fresh service through Pipecat's real frame lifecycle.

        Calling ``service.start()`` directly is not sufficient for streaming
        STT/TTS: it bypasses ``FrameProcessor``'s started state and the task
        manager needed by websocket receive/context tasks.  The runner builds
        fresh services, so it owns their setup and cleanup here.
        """
        from pipecat.clocks.system_clock import SystemClock
        from pipecat.frames.frames import StartFrame
        from pipecat.processors.frame_processor import FrameDirection, FrameProcessorSetup
        from pipecat.utils.asyncio.task_manager import TaskManager, TaskManagerParams

        manager = TaskManager()
        manager.setup(TaskManagerParams(loop=asyncio.get_running_loop()))
        # The runner invokes process_frame() directly and owns the service for
        # one round trip; avoid creating unused input/process queue tasks.
        service._enable_direct_mode = True
        await service.setup(
            FrameProcessorSetup(clock=SystemClock(), task_manager=manager)
        )
        try:
            await service.process_frame(
                StartFrame(
                    audio_in_sample_rate=self.sample_rate,
                    audio_out_sample_rate=self.sample_rate,
                ),
                FrameDirection.DOWNSTREAM,
            )
        except Exception:
            await service.cleanup()
            for task in manager.current_tasks():
                if not task.done():
                    task.cancel()
            await asyncio.gather(*manager.current_tasks(), return_exceptions=True)
            raise
        self._service_task_managers[id(service)] = manager

    async def _stop(self, service: Any) -> None:
        from pipecat.frames.frames import EndFrame
        from pipecat.processors.frame_processor import FrameDirection

        manager = self._service_task_managers.pop(id(service), None)
        try:
            await service.process_frame(EndFrame(), FrameDirection.DOWNSTREAM)
        except Exception:
            # Cleanup must not hide the actual synthesis/transcription error.
            pass
        finally:
            try:
                await service.cleanup()
            except Exception:
                pass
            if manager is not None:
                tasks = [task for task in manager.current_tasks() if not task.done()]
                for task in tasks:
                    task.cancel()
                if tasks:
                    await asyncio.gather(*tasks, return_exceptions=True)

    @staticmethod
    def _raise_frame_error(frame: Any) -> None:
        from pipecat.frames.frames import ErrorFrame

        if isinstance(frame, ErrorFrame):
            raise RoundtripError(f"provider returned an error frame: {frame.error}")

    async def _synthesize(self, sentence: str) -> tuple[bytes, int]:
        from pipecat.frames.frames import TTSAudioRawFrame, TTSSpeakFrame
        from pipecat.processors.frame_processor import FrameDirection
        from app.agent.providers.tts_providers import build_tts_provider

        service = build_tts_provider(
            self.tts_provider,
            model=self.tts_model,
            voice_id=self.voice_id,
            language=self.tts_language or canonical_locale_code(self.language),
            sample_rate=self.sample_rate,
            configured_settings=self.configured_settings,
        )
        audio = bytearray()
        audio_received = asyncio.Event()

        def capture(_service: Any, frame: Any) -> None:
            self._raise_frame_error(frame)
            if isinstance(frame, TTSAudioRawFrame) and frame.audio:
                audio.extend(bytes(frame.audio))
                audio_received.set()

        # HTTP TTS yields audio from run_tts(); websocket TTS pushes it later
        # from a receive/context task.  Listening to the real push-frame event
        # covers both without replacing the provider service.
        service.add_event_handler("on_after_push_frame", capture)
        try:
            await self._start(service)
            self.live_provider_call = True
            await service.process_frame(
                TTSSpeakFrame(text=sentence), FrameDirection.DOWNSTREAM
            )
            if not audio_received.is_set():
                await asyncio.wait_for(audio_received.wait(), timeout=self.timeout_s)
        finally:
            await self._stop(service)
        if not audio:
            raise RoundtripError("TTS returned no PCM audio")
        return bytes(audio), self.sample_rate

    async def _transcribe(self, audio: bytes, sample_rate: int) -> str:
        from pipecat.frames.frames import (
            AudioRawFrame,
            InterimTranscriptionFrame,
            TextFrame,
            TranscriptionFrame,
            UserStartedSpeakingFrame,
            UserStoppedSpeakingFrame,
        )
        from pipecat.processors.frame_processor import FrameDirection
        from app.agent.providers.stt_providers import build_stt_provider

        service = build_stt_provider(
            self.stt_provider,
            model=self.stt_model,
            language=self.stt_language or canonical_locale_code(self.language),
            sample_rate=sample_rate,
            configured_settings=self.configured_settings,
        )
        transcripts: list[str] = []
        transcript_received = asyncio.Event()

        def collect(_service: Any, frame: Any) -> None:
            self._raise_frame_error(frame)
            if isinstance(frame, InterimTranscriptionFrame):
                return
            if isinstance(frame, TranscriptionFrame):
                text = str(getattr(frame, "text", "") or "")
            elif isinstance(frame, TextFrame):
                text = str(getattr(frame, "text", "") or "")
            else:
                return
            text = text.strip()
            if text and (not transcripts or transcripts[-1] != text):
                transcripts.append(text)
                transcript_received.set()

        # Streaming services emit final transcripts from socket callbacks;
        # segmented Whisper services emit them from run_stt() through the normal
        # audio-frame/VAD lifecycle.  Both arrive through this event.
        service.add_event_handler("on_after_push_frame", collect)
        try:
            await self._start(service)
            self.live_provider_call = True
            await service.process_frame(
                UserStartedSpeakingFrame(), FrameDirection.DOWNSTREAM
            )
            # Arbitrary chunks are intentional: streaming providers must not
            # depend on a round-trip test happening to align to a chunk size.
            chunk_size = max(2, int(sample_rate * 0.1) * 2)
            for offset in range(0, len(audio), chunk_size):
                await service.process_frame(
                    AudioRawFrame(
                        audio=audio[offset:offset + chunk_size],
                        sample_rate=sample_rate,
                        num_channels=1,
                    ),
                    FrameDirection.DOWNSTREAM,
                )
                await asyncio.sleep(0)
            await service.process_frame(
                UserStoppedSpeakingFrame(), FrameDirection.DOWNSTREAM
            )
            flush = getattr(service, "flush_audio", None)
            if flush is not None:
                await flush()
            else:
                finalize = getattr(service, "finalize", None)
                if finalize is not None:
                    await finalize()
            if not transcript_received.is_set():
                await asyncio.wait_for(
                    transcript_received.wait(), timeout=self.timeout_s
                )
        finally:
            await self._stop(service)
        transcript = " ".join(transcripts).strip()
        if not transcript:
            raise RoundtripError("STT returned no final transcript")
        return transcript

    async def run(self, sentence: str) -> dict[str, Any]:
        """Execute synthesis and transcription and compare normalized text."""
        if not sentence.strip():
            raise RoundtripError("round-trip sentence must not be empty")
        try:
            audio, sample_rate = await asyncio.wait_for(
                self._synthesize(sentence), timeout=self.timeout_s
            )
            transcript = await asyncio.wait_for(
                self._transcribe(audio, sample_rate), timeout=self.timeout_s
            )
        except asyncio.TimeoutError as exc:
            raise RoundtripError("provider round trip timed out") from exc
        expected = normalize_transcript(sentence)
        actual = normalize_transcript(transcript)
        similarity = transcript_similarity(sentence, transcript)
        passed = bool(actual) and (expected == actual or similarity >= 0.92)
        return {
            "sentence": sentence,
            "transcribed": transcript,
            "similarity": round(similarity, 4),
            "passed": passed,
            "sample_rate": sample_rate,
            "audio_wav_base64": pcm16_to_wav_base64(audio, sample_rate),
            "comparison": "unicode_normalized_exact_or_similarity_0.92",
            "real_world_accuracy_verified": False,
        }


def normalize_transcript(value: str) -> str:
    text = unicodedata.normalize("NFKC", value or "").casefold()
    text = "".join(char if char.isalnum() else " " for char in text)
    return re.sub(r"\s+", " ", text).strip()


def transcript_similarity(expected: str, actual: str) -> float:
    left, right = normalize_transcript(expected), normalize_transcript(actual)
    if not left or not right:
        return 0.0
    if left == right:
        return 1.0
    return SequenceMatcher(None, left, right).ratio()


def compare_transcripts(expected: str, actual: str) -> dict[str, Any]:
    similarity = transcript_similarity(expected, actual)
    return {
        "expected": expected,
        "actual": actual,
        "similarity": round(similarity, 4),
        "passed": bool(normalize_transcript(actual)) and (
            normalize_transcript(expected) == normalize_transcript(actual) or similarity >= 0.92
        ),
    }


def pcm16_to_wav_base64(audio: bytes, sample_rate: int) -> str:
    """Wrap PCM16 mono audio in a real WAV container for the dashboard player."""
    if sample_rate <= 0:
        raise ValueError("sample_rate must be positive")
    buffer = io.BytesIO()
    with wave.open(buffer, "wb") as handle:
        handle.setnchannels(1)
        handle.setsampwidth(2)
        handle.setframerate(sample_rate)
        handle.writeframes(audio)
    return base64.b64encode(buffer.getvalue()).decode("ascii")


def _select_candidate(route: Mapping[str, Any], category: str, requested: str | None) -> dict[str, Any]:
    key = f"available_{category}"
    candidates = list(route.get(key) or [])
    if requested:
        candidates = [item for item in candidates if item["provider"] == requested]
    if not candidates:
        raise LanguageRoutingError(
            route.get("requested_code", ""),
            message=f"No configured/selectable {category.upper()} provider for this round trip",
        )
    return candidates[0]


async def run_language_roundtrip(
    language: str,
    sentence: str | None = None,
    *,
    tts_provider: str | None = None,
    stt_provider: str | None = None,
    voice_id: str | None = None,
    runner: Any = None,
    configured_settings: Any = settings,
) -> dict[str, Any]:
    """Run and record a round trip without conflating fake and live results."""
    canonical = canonical_language_code(language)
    route = route_for_language(language, require_configured=runner is None)
    if sentence is None:
        sentence = sample_sentence(canonical)
    sentence = sentence.strip()
    if not sentence or len(sentence) > 1000:
        raise ValueError("round-trip sentence must contain 1..1000 characters")
    if runner is None:
        stt = _select_candidate(route, "stt", stt_provider)
        tts = _select_candidate(route, "tts", tts_provider)
        runner = PipecatRoundtripRunner(
            language=canonical_locale_code(language),
            stt_provider=stt["provider"],
            tts_provider=tts["provider"],
            voice_id=voice_id,
            stt_model=stt.get("default_model"),
            tts_model=tts.get("default_model"),
            stt_language=stt.get("locale"),
            tts_language=tts.get("locale"),
            configured_settings=configured_settings,
        )
    try:
        result = await runner.run(sentence)
    except Exception as exc:
        # Provider/network failures are failed tests, not successful tests and
        # not silent pass-throughs.  Configuration/route errors above remain
        # refusals rather than being mislabeled as language quality failures.
        result = {
            "sentence": sentence,
            "transcribed": "",
            "similarity": 0.0,
            "passed": False,
            "error": str(exc),
            "comparison": "not_completed",
            "real_world_accuracy_verified": False,
        }
    result = {
        **result,
        "language": canonical,
        "requested_code": canonical_locale_code(language),
        "tested": True,
        "status": "tested",
        "roundtrip_status": "passed" if result.get("passed") else "failed",
        "live_provider_call": bool(getattr(runner, "live_provider_call", False)),
        "note": "Round-trip similarity is not real-world accuracy verification.",
    }
    record_roundtrip_result(canonical, result)
    return result


# Backwards-friendly short name for API and tests.
run_roundtrip = run_language_roundtrip


__all__ = [
    "PipecatRoundtripRunner",
    "RoundtripError",
    "compare_transcripts",
    "normalize_transcript",
    "pcm16_to_wav_base64",
    "run_language_roundtrip",
    "run_roundtrip",
    "transcript_similarity",
]
