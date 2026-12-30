"""Round-trip check for one language: TTS a sentence, STT it back, compare (Part 7, P31).

This catches a broken language or a broken provider pair. It does NOT measure real-world
accuracy: the sentence is clean, read by a synthetic voice, and the score is a plain
character similarity. A pass sets the language to ``tested``. A fail or a missing sample
leaves it ``untested``.

The default callables drive the real Pipecat services that ``build_tts_provider`` and
``build_stt_provider`` return. Tests replace only the network, never these classes.
"""

from __future__ import annotations

import asyncio
import difflib
import unicodedata
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Awaitable, Callable

from app.services.language_catalog_service import (
    UnsupportedLanguageError,
    load_roundtrip_results,
    normalise_language,
    record_roundtrip_result,
    route_language,
)

PASS_THRESHOLD = 0.75
SAMPLE_RATE = 8000  # the telephony pipeline runs at 8 kHz PCM16

# One short sentence per base language. Written for this check: plain words, no numbers or
# names that a provider might normalise differently. A language without an entry cannot be
# round-tripped, and it stays untested.
SAMPLE_SENTENCES: dict[str, str] = {
    "en": "Your appointment is confirmed for tomorrow morning.",
    "es": "Su cita está confirmada para mañana por la mañana.",
    "fr": "Votre rendez-vous est confirmé pour demain matin.",
    "de": "Ihr Termin ist für morgen früh bestätigt.",
    "it": "Il suo appuntamento è confermato per domani mattina.",
    "pt": "Sua consulta está confirmada para amanhã de manhã.",
    "nl": "Uw afspraak is bevestigd voor morgenochtend.",
    "hi": "आपकी अपॉइंटमेंट कल सुबह के लिए पक्की हो गई है।",
    "ar": "تم تأكيد موعدك صباح الغد.",
    "bn": "আপনার অ্যাপয়েন্টমেন্ট আগামীকাল সকালের জন্য নিশ্চিত হয়েছে।",
    "ja": "ご予約は明日の朝で確定しました。",
    "zh": "您的预约已确认在明天早上。",
    "ru": "Ваша запись подтверждена на завтра утром.",
    "ko": "예약이 내일 아침으로 확정되었습니다.",
    "tr": "Randevunuz yarın sabah için onaylandı.",
    "pl": "Pana wizyta została potwierdzona na jutro rano.",
    "sv": "Ditt besök är bekräftat för i morgon förmiddag.",
    "id": "Janji temu Anda sudah dikonfirmasi untuk besok pagi.",
    "vi": "Lịch hẹn của bạn đã được xác nhận vào sáng mai.",
    "th": "นัดหมายของคุณได้รับการยืนยันสำหรับพรุ่งนี้เช้าแล้ว",
    "uk": "Ваш запис підтверджено на завтра вранці.",
}


class NoSampleSentenceError(UnsupportedLanguageError):
    """The language is in the catalog but has no round-trip sentence yet."""


@dataclass(frozen=True)
class RoundtripResult:
    code: str
    stt_provider: str
    tts_provider: str
    expected: str
    heard: str
    score: float
    passed: bool
    checked_at: str

    def as_dict(self) -> dict:
        return asdict(self)


def sample_sentence(code: str) -> str:
    base = normalise_language(code)
    if base not in SAMPLE_SENTENCES:
        raise NoSampleSentenceError(
            f"no round-trip sentence for {base!r}; the language stays untested until one is added"
        )
    return SAMPLE_SENTENCES[base]


def _fold(text: str) -> str:
    """Lowercase, drop punctuation and spaces, so only the letters are compared."""
    kept = [
        ch.lower()
        for ch in text
        if not unicodedata.category(ch).startswith(("P", "Z", "S"))
    ]
    return "".join(kept)


def similarity(expected: str, heard: str) -> float:
    a, b = _fold(expected), _fold(heard)
    if not a and not b:
        return 1.0
    if not a or not b:
        return 0.0
    return difflib.SequenceMatcher(None, a, b).ratio()


SynthesizeFn = Callable[[str, str, str], Awaitable[bytes]]  # (text, code, tts_provider) -> pcm16
TranscribeFn = Callable[[bytes, str, str], Awaitable[str]]  # (pcm16, code, stt_provider) -> text


async def run_roundtrip(
    code: str,
    *,
    synthesize: SynthesizeFn,
    transcribe: TranscribeFn,
    stt_provider: str,
    tts_provider: str,
    threshold: float = PASS_THRESHOLD,
    store_path: Path | None = None,
    record: bool = True,
) -> RoundtripResult:
    base = normalise_language(code)
    text = sample_sentence(base)
    audio = await synthesize(text, base, tts_provider)
    if not audio:
        raise RuntimeError(f"{tts_provider} returned no audio for {base!r}")
    heard = await transcribe(audio, base, stt_provider)
    score = round(similarity(text, heard), 4)
    result = RoundtripResult(
        code=base,
        stt_provider=stt_provider,
        tts_provider=tts_provider,
        expected=text,
        heard=heard,
        score=score,
        passed=score >= threshold,
        checked_at=datetime.now(timezone.utc).isoformat(timespec="seconds"),
    )
    if record:
        record_roundtrip_result(result.as_dict(), path=store_path)
    return result


async def run_language_check(
    code: str,
    *,
    selectable: Callable[[str, str], bool] | None = None,
    synthesize: SynthesizeFn | None = None,
    transcribe: TranscribeFn | None = None,
    store_path: Path | None = None,
) -> RoundtripResult:
    """Route the language, then run its round trip on the chosen providers.

    Raises ``UnsupportedLanguageError`` or ``NoSelectableProviderError`` before any provider
    is touched, so an unroutable language never reaches a network call.
    """
    route = route_language(code, selectable=selectable, results=load_roundtrip_results(store_path))
    sample_sentence(route.code)  # refuse early when there is no sample
    return await run_roundtrip(
        route.code,
        synthesize=synthesize or default_synthesize,
        transcribe=transcribe or default_transcribe,
        stt_provider=route.stt_provider,
        tts_provider=route.tts_provider,
        store_path=store_path,
    )


# ------------------------------------------------------------------ default (real services)


async def _run_until(processor, frames: list, done, timeout: float = 30.0) -> list:
    """Run one processor in a real Pipecat pipeline until ``done(frames_so_far)`` is true."""
    from pipecat.pipeline.pipeline import Pipeline
    from pipecat.pipeline.runner import PipelineRunner
    from pipecat.pipeline.task import PipelineTask
    from pipecat.processors.frame_processor import FrameProcessor

    collected: list = []

    class _Sink(FrameProcessor):
        async def process_frame(self, frame, direction):  # type: ignore[override]
            await super().process_frame(frame, direction)
            collected.append(frame)
            await self.push_frame(frame, direction)

    task = PipelineTask(Pipeline([processor, _Sink()]), cancel_on_idle_timeout=False)
    runner = PipelineRunner(handle_sigint=False, handle_sigterm=False)

    async def feed() -> None:
        for frame in frames:
            await task.queue_frame(frame)

    async def watch() -> None:
        while not done(collected):
            await asyncio.sleep(0.05)

    runner_task = asyncio.create_task(runner.run(task))
    feeder = asyncio.create_task(feed())
    try:
        await asyncio.wait_for(watch(), timeout=timeout)
    finally:
        # Teardown only: the frames we need have already arrived. Cancelling is used because
        # some Pipecat services (Cartesia) do not drain on EndFrame.
        feeder.cancel()
        await task.cancel()
        try:
            await asyncio.wait_for(runner_task, timeout=10)
        except (asyncio.CancelledError, asyncio.TimeoutError):
            pass
    return collected


async def default_synthesize(text: str, code: str, tts_provider: str) -> bytes:
    from pipecat.frames.frames import TTSAudioRawFrame, TTSSpeakFrame

    from app.agent.providers.tts_providers import build_tts_provider

    service = build_tts_provider(tts_provider, language=code)
    frames = await _run_until(
        service,
        [TTSSpeakFrame(text=text)],
        done=lambda fs: any(isinstance(f, TTSAudioRawFrame) for f in fs),
    )
    return b"".join(f.audio for f in frames if isinstance(f, TTSAudioRawFrame))


async def default_transcribe(audio: bytes, code: str, stt_provider: str) -> str:
    from pipecat.frames.frames import InputAudioRawFrame, TranscriptionFrame

    from app.agent.providers.stt_providers import build_stt_provider

    service = build_stt_provider(stt_provider, language=code, sample_rate=SAMPLE_RATE)
    frames = await _run_until(
        service,
        [InputAudioRawFrame(audio=audio, sample_rate=SAMPLE_RATE, num_channels=1)],
        done=lambda fs: any(isinstance(f, TranscriptionFrame) for f in fs),
    )
    return " ".join(f.text for f in frames if isinstance(f, TranscriptionFrame)).strip()
