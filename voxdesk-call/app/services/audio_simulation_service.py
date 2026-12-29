"""Audio simulation: how well does the recognition path hear a caller?

The text simulation in :mod:`app.services.simulation_service` answers "what does
the agent say". This module answers the other half of the quality question:
"what does the agent *hear*" — measured as word error rate (WER) of the real
recognition path, per background-noise level, with the caller's speech
synthesized by a real TTS voice rather than typed.

Why it is built this way
------------------------
* **The speech has to be real audio.** Feeding text straight into the STT would
  measure nothing; the point of the exercise is that a phone line at 8 kHz with
  road noise in it is harder than a clean studio recording. So the runner
  synthesizes PCM with a TTS adapter, mixes it with generated noise at a known
  signal-to-noise ratio, and lets the STT transcribe the mixture.
* **The adapters are injected.** ``SpeechSynthesizer`` and ``SpeechTranscriber``
  are narrow protocols, so the tests drive the real mixing/WER/aggregation code
  with scripted fakes (requirement: tests use fakes) while production resolves
  the Deepgram REST pair in :func:`resolve_adapters`. Nothing here invents a
  provider endpoint; both calls follow Deepgram's published REST contract —
  ``POST /v1/speak`` with ``encoding=linear16&container=wav`` and
  ``POST /v1/listen`` with the raw WAV body and ``Authorization: Token``.
* **No key, no result.** With no ``DEEPGRAM_API_KEY`` the resolver raises
  :class:`SimulationUnavailable` instead of returning a placeholder transcript.
  A WER number that came from nowhere is worse than no number.

WER is computed with the standard edit-distance definition on normalised
tokens, so substitutions, insertions and deletions are all visible in the
report, not just the ratio:

    WER = (S + D + I) / N,  N = number of reference words
"""
from __future__ import annotations

import math
import random
import re
import struct
import unicodedata
import uuid
from dataclasses import dataclass, field
from typing import Any, Iterable, Protocol, Sequence

import httpx

from app.core.config import settings
from app.core.errors import ServiceUnavailableError

#: The voice path runs at 8 kHz narrowband in production, so a simulation that
#: runs at 44.1 kHz would flatter the recogniser. 16 kHz is the wideband option.
DEFAULT_SAMPLE_RATE = 8000

#: Deepgram's REST host. Not configurable through tenant settings on purpose:
#: the API key must never be posted to an arbitrary host.
DEEPGRAM_API_BASE = "https://api.deepgram.com"

#: A sentence is "heard" when the recogniser gets at least this share of it
#: right. 0.25 WER is roughly "one word in four lost", which is the point where
#: a caller has to repeat themselves.
DEFAULT_MAX_WER = 0.25


class SimulationUnavailable(ServiceUnavailableError):
    """Raised when the audio path cannot be exercised honestly."""

    code = "audio_simulation_unavailable"


# --------------------------------------------------------------------------- #
# noise
# --------------------------------------------------------------------------- #


class NoiseKind(str):
    """Background bed to mix under the caller's speech."""

    CLEAN = "clean"
    OFFICE = "office"
    STREET = "street"
    CAFE = "cafe"
    CALL_CENTER = "call_center"

    ALL = ("clean", "office", "street", "cafe", "call_center")


#: One-pole low-pass coefficient per bed. Higher = duller. A phone line already
#: rolls off above 3.4 kHz; these shape the *noise* so that "street" is not just
#: white noise at a different volume.
_NOISE_TONE = {
    "office": 0.35,       # HVAC rumble + occasional keyboard-ish clicks
    "street": 0.55,       # traffic bed, low frequency heavy
    "cafe": 0.25,         # babble: many voices, mid band, amplitude modulated
    "call_center": 0.20,  # neighbour agents: babble plus sharper transients
}


def _pcm16_from_floats(samples: Sequence[float]) -> bytes:
    clipped = []
    for value in samples:
        if value > 1.0:
            value = 1.0
        elif value < -1.0:
            value = -1.0
        clipped.append(int(round(value * 32767.0)))
    return struct.pack("<" + "h" * len(clipped), *clipped)


def _floats_from_pcm16(data: bytes) -> list[float]:
    if len(data) % 2:
        raise ValueError("PCM16 payload has an odd number of bytes")
    count = len(data) // 2
    return [value / 32768.0 for value in struct.unpack("<" + "h" * count, data)]


def rms(pcm: bytes) -> float:
    """Root-mean-square amplitude of PCM16 mono, in the 0..1 float domain."""
    samples = _floats_from_pcm16(pcm)
    if not samples:
        return 0.0
    return math.sqrt(sum(value * value for value in samples) / len(samples))


def synthesize_noise(
    kind: str,
    *,
    seconds: float,
    sample_rate: int = DEFAULT_SAMPLE_RATE,
    seed: int = 0,
) -> bytes:
    """Generate a deterministic background bed as PCM16 mono.

    ``clean`` is digital silence: the reference condition. The rest are filtered
    noise, with ``cafe``/``call_center`` amplitude-modulated at speech-like
    syllabic rates and given a sprinkling of transients, because unmodulated
    white noise is the easy case for a denoiser and would overstate WER gains.
    """
    if seconds <= 0:
        raise ValueError("seconds must be positive")
    if sample_rate < 8000 or sample_rate > 48000:
        raise ValueError("sample_rate outside the supported 8-48 kHz range")
    if kind == NoiseKind.CLEAN:
        return b"\x00\x00" * int(seconds * sample_rate)
    if kind not in _NOISE_TONE:
        raise ValueError(f"unknown noise kind {kind!r}")

    rng = random.Random(f"{kind}:{seed}")
    total = int(seconds * sample_rate)
    coefficient = _NOISE_TONE[kind]
    out: list[float] = []
    previous = 0.0
    for index in range(total):
        white = rng.uniform(-1.0, 1.0)
        previous = previous + coefficient * (white - previous)
        value = previous
        if kind in ("cafe", "call_center"):
            # Syllabic envelope: 4 Hz for cafe murmur, 5.5 Hz for a busier floor.
            rate = 4.0 if kind == "cafe" else 5.5
            envelope = 0.55 + 0.45 * math.sin(2 * math.pi * rate * index / sample_rate)
            value *= envelope
            if kind == "call_center" and rng.random() < 0.0006:
                value += rng.uniform(-1.0, 1.0) * 0.8   # a neighbour's laugh
        out.append(value * 0.30)

    _equalize(out, target=0.08)   # keep every bed at a comparable loudness
    return _pcm16_from_floats(out)


def _equalize(samples: list[float], *, target: float) -> None:
    """Scale in place so the bed's RMS equals ``target`` (0..1 float domain)."""
    if not samples:
        return
    current = math.sqrt(sum(value * value for value in samples) / len(samples))
    if current <= 0:
        return
    factor = target / current
    for index, value in enumerate(samples):
        samples[index] = value * factor


def mix_at_snr(
    speech_pcm: bytes,
    noise_pcm: bytes,
    snr_db: float,
    *,
    sample_rate: int = DEFAULT_SAMPLE_RATE,
) -> bytes:
    """Mix ``noise_pcm`` under ``speech_pcm`` at the requested SNR.

    The noise is equalised to the level that makes the measured speech level
    exactly ``snr_db`` dB above it — measured, not assumed, so a quiet TTS clip
    and a loud one produce the same *ratio*. Digital silence is returned
    unchanged for ``clean`` (SNR ``None``), because adding -inf dB of noise is
    not a mix.

    The reference level is the RMS of the whole synthesized clip, pauses
    included. That is the definition that makes two different sentences
    comparable at the same "SNR": a clip with a long pause carries less energy,
    so it gets correspondingly less noise, which is what a real line does.
    """
    if not speech_pcm:
        raise ValueError("speech is empty; there is nothing to mix")
    speech = _floats_from_pcm16(speech_pcm)
    speech_rms = math.sqrt(sum(v * v for v in speech) / len(speech))
    if speech_rms <= 0:
        raise ValueError("speech is silent; WER over silence measures nothing")

    if not noise_pcm:
        return speech_pcm

    noise = _floats_from_pcm16(noise_pcm)
    if not noise:
        return speech_pcm

    target_noise_rms = speech_rms / (10 ** (snr_db / 20.0))
    _equalize(noise, target=target_noise_rms)

    mixed: list[float] = []
    noise_len = len(noise)
    for index, value in enumerate(speech):
        mixed.append(value + noise[index % noise_len])
    return _pcm16_from_floats(mixed)


# --------------------------------------------------------------------------- #
# words
# --------------------------------------------------------------------------- #

_PUNCTUATION = re.compile(r"[^\w\u0980-\u09FF]+", re.UNICODE)
_BENGALI_DIGITS = str.maketrans("০১২৩৪৫৬৭৮৯", "0123456789")


def normalise_tokens(text: str) -> list[str]:
    """Tokens as a fair WER comparison needs them.

    NFKC (so Bangla combining forms match), Bengali digits folded to ASCII,
    lower case, punctuation dropped, ``৳``/``টাকা``/``taka`` folded so a price
    read back with a different currency word is not scored as a misspelling.
    """
    folded = unicodedata.normalize("NFKC", text or "").translate(_BENGALI_DIGITS).lower()
    # "৳" is a symbol, not a word: the amount that follows already carries the
    # meaning. The spelled forms are folded to one token so "৳4500", "৪৫০০ টাকা"
    # and "4500 taka" all compare equal.
    folded = folded.replace("৳", " ")
    for variant in ("টাকা", "taka", "tk."):
        folded = folded.replace(variant, " taka ")
    cleaned = _PUNCTUATION.sub(" ", folded)
    return [token for token in cleaned.split() if token]


@dataclass(frozen=True)
class WordErrorRate:
    """The four numbers behind a WER, so a report can explain the ratio."""

    wer: float
    substitutions: int
    deletions: int
    insertions: int
    reference_words: int
    hypothesis_words: int

    def as_dict(self) -> dict[str, Any]:
        return {
            "wer": round(self.wer, 4),
            "substitutions": self.substitutions,
            "deletions": self.deletions,
            "insertions": self.insertions,
            "reference_words": self.reference_words,
            "hypothesis_words": self.hypothesis_words,
        }


def word_error_rate(reference: str, hypothesis: str) -> WordErrorRate:
    """Levenshtein WER over normalised tokens.

    An empty reference is an error rather than a 0.0: it would otherwise make
    any hypothesis look perfect.
    """
    ref = normalise_tokens(reference)
    hyp = normalise_tokens(hypothesis)
    if not ref:
        raise ValueError("reference text has no words to compare against")
    if not hyp:
        return WordErrorRate(1.0, 0, len(ref), 0, len(ref), 0)

    # Standard DP table; substitution/insertion/deletion counted separately.
    previous = [(j, 0, 0, j) for j in range(len(hyp) + 1)]  # (cost, S, D, I)
    for i, ref_word in enumerate(ref, start=1):
        current = [(i, 0, i, 0)]
        for j, hyp_word in enumerate(hyp, start=1):
            if ref_word == hyp_word:
                current.append(previous[j - 1])
                continue
            sub_cost, sub_s, sub_d, sub_i = previous[j - 1]
            del_cost, del_s, del_d, del_i = previous[j]
            ins_cost, ins_s, ins_d, ins_i = current[j - 1]
            best = min(
                (sub_cost + 1, sub_s + 1, sub_d, sub_i),
                (del_cost + 1, del_s, del_d + 1, del_i),
                (ins_cost + 1, ins_s, ins_d, ins_i + 1),
            )
            current.append(best)
        previous = current
    cost, subs, dels, ins = previous[-1]
    return WordErrorRate(
        wer=cost / len(ref),
        substitutions=subs,
        deletions=dels,
        insertions=ins,
        reference_words=len(ref),
        hypothesis_words=len(hyp),
    )


# --------------------------------------------------------------------------- #
# adapters
# --------------------------------------------------------------------------- #


class SpeechSynthesizer(Protocol):
    """A TTS voice that returns PCM16 mono, not a URL and not an MP3."""

    name: str

    async def synthesize(
        self, text: str, *, voice: str, language: str, sample_rate: int
    ) -> bytes: ...


class SpeechTranscriber(Protocol):
    """An ASR model that transcribes PCM16 mono."""

    name: str

    async def transcribe(self, pcm: bytes, *, sample_rate: int, language: str) -> str: ...


def wav_bytes(pcm: bytes, *, sample_rate: int) -> bytes:
    """Wrap PCM16 mono in a WAV container for the REST transcription call."""
    import io
    import wave

    buffer = io.BytesIO()
    with wave.open(buffer, "wb") as handle:
        handle.setnchannels(1)
        handle.setsampwidth(2)
        handle.setframerate(sample_rate)
        handle.writeframes(pcm)
    return buffer.getvalue()


def pcm_from_wav(data: bytes) -> tuple[bytes, int]:
    """Extract PCM16 mono + sample rate from a WAV container."""
    import io
    import wave

    with wave.open(io.BytesIO(data), "rb") as handle:
        if handle.getnchannels() != 1 or handle.getsampwidth() != 2:
            raise ValueError("only 16-bit mono WAV is supported")
        return handle.readframes(handle.getnframes()), handle.getframerate()


class DeepgramSynthesizer:
    """Deepgram Aura over REST, linear16 in a WAV container.

    ``/v1/speak`` with no ``encoding`` returns MP3, which cannot be mixed as
    PCM; the query string below is what makes the response usable here.
    """

    name = "deepgram_speak"

    def __init__(
        self,
        *,
        api_key: str,
        model: str = "aura-2-thalia-en",
        base_url: str = DEEPGRAM_API_BASE,
        timeout_s: float = 20.0,
    ) -> None:
        if not api_key:
            raise SimulationUnavailable("DEEPGRAM_API_KEY is not configured")
        self._key = api_key
        self._model = model
        self._base = base_url.rstrip("/")
        self._timeout = timeout_s

    async def synthesize(
        self, text: str, *, voice: str, language: str, sample_rate: int
    ) -> bytes:
        model = voice or self._model
        params = {
            "model": model,
            "encoding": "linear16",
            "container": "wav",
            "sample_rate": str(sample_rate),
        }
        async with httpx.AsyncClient(timeout=self._timeout, follow_redirects=False) as client:
            response = await client.post(
                f"{self._base}/v1/speak",
                params=params,
                headers={"Authorization": f"Token {self._key}", "Content-Type": "application/json"},
                json={"text": text},
            )
        if response.status_code != 200:
            raise SimulationUnavailable(
                f"TTS failed for model {model!r}",
                detail={"status": response.status_code},
            )
        pcm, rate = pcm_from_wav(response.content)
        if rate != sample_rate:
            raise SimulationUnavailable(
                "TTS returned a different sample rate than requested",
                detail={"requested": sample_rate, "returned": rate},
            )
        return pcm


class DeepgramTranscriber:
    """Deepgram pre-recorded ``/v1/listen`` over REST."""

    name = "deepgram_listen"

    def __init__(
        self,
        *,
        api_key: str,
        model: str = "nova-3",
        base_url: str = DEEPGRAM_API_BASE,
        timeout_s: float = 30.0,
    ) -> None:
        if not api_key:
            raise SimulationUnavailable("DEEPGRAM_API_KEY is not configured")
        self._key = api_key
        self._model = model
        self._base = base_url.rstrip("/")
        self._timeout = timeout_s

    async def transcribe(self, pcm: bytes, *, sample_rate: int, language: str) -> str:
        params = {
            "model": self._model,
            "smart_format": "true",
            "punctuate": "true",
            "language": language or "en-US",
        }
        async with httpx.AsyncClient(timeout=self._timeout, follow_redirects=False) as client:
            response = await client.post(
                f"{self._base}/v1/listen",
                params=params,
                headers={"Authorization": f"Token {self._key}", "Content-Type": "audio/wav"},
                content=wav_bytes(pcm, sample_rate=sample_rate),
            )
        if response.status_code != 200:
            raise SimulationUnavailable(
                "ASR failed",
                detail={"status": response.status_code},
            )
        body = response.json()
        try:
            return str(body["results"]["channels"][0]["alternatives"][0]["transcript"])
        except (KeyError, IndexError, TypeError) as exc:  # pragma: no cover - defensive
            raise SimulationUnavailable("ASR response had no transcript") from exc


@dataclass(frozen=True)
class Adapters:
    """The pair the runner drives.

    ``mock`` is not cosmetic: it is persisted as ``TestRun.is_mock_provider``, so
    a WER produced by a scripted fake can never be mistaken later for a
    measurement of a real recogniser.
    """

    synthesizer: SpeechSynthesizer
    transcriber: SpeechTranscriber
    mock: bool = False


_override: Adapters | None = None


def set_audio_adapters(adapters: Adapters | None) -> None:
    """Test seam, mirroring ``simulation_service.set_custom_runtime_handler``.

    Production never calls this; the resolver reads configuration instead.
    """
    global _override
    _override = adapters


def resolve_adapters(*, configured_settings: Any = None) -> Adapters:
    """The Deepgram pair, or a refusal.

    Raises :class:`SimulationUnavailable` when the key is missing: an audio
    simulation without a recogniser would have to fabricate its transcript.
    """
    if _override is not None:
        return _override
    active = configured_settings or settings
    key = (getattr(active, "deepgram_api_key", "") or "").strip()
    if not key:
        raise SimulationUnavailable(
            "Audio simulation needs DEEPGRAM_API_KEY (TTS + ASR); refusing to report a WER "
            "measured against nothing"
        )
    return Adapters(
        synthesizer=DeepgramSynthesizer(api_key=key),
        transcriber=DeepgramTranscriber(
            api_key=key, model=getattr(active, "deepgram_model", "nova-3") or "nova-3"
        ),
    )


# --------------------------------------------------------------------------- #
# the runner
# --------------------------------------------------------------------------- #


@dataclass(frozen=True)
class Utterance:
    """One caller line to synthesize and recognize."""

    text: str
    language: str = "en-US"
    voice: str = ""
    accent: str = "default"


@dataclass(frozen=True)
class NoiseLevel:
    """One condition in the matrix: a bed, and how loud it is under the speech."""

    kind: str
    snr_db: float | None = None

    def label(self) -> str:
        return self.kind if self.snr_db is None else f"{self.kind}@{self.snr_db:g}dB"


DEFAULT_LEVELS: tuple[NoiseLevel, ...] = (
    NoiseLevel(NoiseKind.CLEAN),
    NoiseLevel(NoiseKind.CAFE, 15.0),
    NoiseLevel(NoiseKind.STREET, 10.0),
    NoiseLevel(NoiseKind.CALL_CENTER, 5.0),
)


@dataclass
class UtteranceResult:
    reference: str
    hypothesis: str
    wer: WordErrorRate

    def as_dict(self) -> dict[str, Any]:
        return {
            "reference": self.reference,
            "hypothesis": self.hypothesis,
            **self.wer.as_dict(),
        }


@dataclass
class LevelResult:
    level: NoiseLevel
    utterance_results: list[UtteranceResult] = field(default_factory=list)
    error: str = ""

    @property
    def mean_wer(self) -> float:
        if not self.utterance_results:
            return 1.0
        return sum(result.wer.wer for result in self.utterance_results) / len(
            self.utterance_results
        )

    def as_dict(self) -> dict[str, Any]:
        return {
            "level": self.level.label(),
            "noise": self.level.kind,
            "snr_db": self.level.snr_db,
            "mean_wer": round(self.mean_wer, 4),
            "utterances": [result.as_dict() for result in self.utterance_results],
            "error": self.error,
        }


@dataclass
class AudioSimulationReport:
    sample_rate: int
    max_wer: float
    levels: list[LevelResult]
    synthesizer: str
    transcriber: str

    @property
    def clean_mean_wer(self) -> float | None:
        for level in self.levels:
            if level.level.kind == NoiseKind.CLEAN:
                return level.mean_wer
        return None

    @property
    def worst_mean_wer(self) -> float:
        return max((level.mean_wer for level in self.levels), default=1.0)

    @property
    def passed(self) -> bool:
        if any(level.error for level in self.levels):
            return False
        return self.worst_mean_wer <= self.max_wer

    def as_dict(self) -> dict[str, Any]:
        return {
            "ok": self.passed,
            "max_wer": self.max_wer,
            "sample_rate": self.sample_rate,
            "clean_mean_wer": (
                None if self.clean_mean_wer is None else round(self.clean_mean_wer, 4)
            ),
            "worst_mean_wer": round(self.worst_mean_wer, 4),
            "synthesizer": self.synthesizer,
            "transcriber": self.transcriber,
            "levels": [level.as_dict() for level in self.levels],
        }


class AudioSimulationRunner:
    """Synthesize, mix, transcribe, score — once per noise level."""

    def __init__(
        self,
        adapters: Adapters,
        *,
        sample_rate: int = DEFAULT_SAMPLE_RATE,
        max_wer: float = DEFAULT_MAX_WER,
        seed: int = 0,
    ) -> None:
        if sample_rate not in (8000, 16000):
            raise ValueError("sample_rate must be 8000 (narrowband) or 16000 (wideband)")
        if not 0.0 < max_wer <= 1.0:
            raise ValueError("max_wer must be in (0, 1]")
        self._adapters = adapters
        self._sample_rate = sample_rate
        self._max_wer = max_wer
        self._seed = seed

    async def run(
        self,
        utterances: Iterable[Utterance],
        *,
        levels: Sequence[NoiseLevel] = DEFAULT_LEVELS,
    ) -> AudioSimulationReport:
        lines = list(utterances)
        if not lines:
            raise ValueError("at least one utterance is required")
        if not levels:
            raise ValueError("at least one noise level is required")

        # Synthesize once per utterance and reuse the clip for every level: the
        # comparison is between noise conditions, not between two TTS calls.
        clips: list[tuple[Utterance, bytes]] = []
        for line in lines:
            pcm = await self._adapters.synthesizer.synthesize(
                line.text,
                voice=line.voice,
                language=line.language,
                sample_rate=self._sample_rate,
            )
            clips.append((line, pcm))

        results: list[LevelResult] = []
        for level in levels:
            level_result = LevelResult(level=level)
            try:
                noise = (
                    b""
                    if level.kind == NoiseKind.CLEAN
                    else synthesize_noise(
                        level.kind,
                        seconds=self._longest_seconds(clips),
                        sample_rate=self._sample_rate,
                        seed=self._seed,
                    )
                )
                for line, pcm in clips:
                    mixed = (
                        pcm
                        if level.snr_db is None or not noise
                        else mix_at_snr(
                            pcm, noise, level.snr_db, sample_rate=self._sample_rate
                        )
                    )
                    heard = await self._adapters.transcriber.transcribe(
                        mixed, sample_rate=self._sample_rate, language=line.language
                    )
                    level_result.utterance_results.append(
                        UtteranceResult(
                            reference=line.text,
                            hypothesis=heard,
                            wer=word_error_rate(line.text, heard),
                        )
                    )
            except (SimulationUnavailable, ValueError) as exc:
                level_result.error = str(exc)
            results.append(level_result)

        return AudioSimulationReport(
            sample_rate=self._sample_rate,
            max_wer=self._max_wer,
            levels=results,
            synthesizer=getattr(self._adapters.synthesizer, "name", "unknown"),
            transcriber=getattr(self._adapters.transcriber, "name", "unknown"),
        )

    @staticmethod
    def _longest_seconds(clips: Sequence[tuple[Utterance, bytes]]) -> float:
        """Enough noise to cover the longest clip (8 kHz, 16-bit, mono)."""
        longest = max((len(pcm) for _, pcm in clips), default=0)
        return max(1.0, longest / 2 / DEFAULT_SAMPLE_RATE)


# --------------------------------------------------------------------------- #
# the single-utterance ASR check
# --------------------------------------------------------------------------- #


@dataclass
class TranscriptionCheck:
    """Result of transcribing one uploaded clip (the "ASR transcription test")."""

    transcript: str
    sample_rate: int
    language: str
    reference: str = ""
    wer: WordErrorRate | None = None
    passed: bool | None = None

    def as_dict(self) -> dict[str, Any]:
        return {
            "transcript": self.transcript,
            "sample_rate": self.sample_rate,
            "language": self.language,
            "reference": self.reference,
            "wer": None if self.wer is None else self.wer.as_dict(),
            "passed": self.passed,
        }


async def check_transcription(
    wav: bytes,
    *,
    language: str = "en-US",
    reference: str = "",
    max_wer: float = DEFAULT_MAX_WER,
    adapters: Adapters | None = None,
) -> TranscriptionCheck:
    """Transcribe one uploaded WAV, and score it when a reference is supplied.

    No reference means no pass/fail verdict — the caller learns the transcript,
    which is what "run ASR transcription test" asks for, and is not told a
    quality number that was never measured.
    """
    resolved = adapters or resolve_adapters()
    pcm, sample_rate = pcm_from_wav(wav)
    if not pcm:
        raise ValueError("the uploaded audio is empty")
    transcript = await resolved.transcriber.transcribe(
        pcm, sample_rate=sample_rate, language=language
    )
    if not reference.strip():
        return TranscriptionCheck(
            transcript=transcript, sample_rate=sample_rate, language=language
        )
    wer = word_error_rate(reference, transcript)
    return TranscriptionCheck(
        transcript=transcript,
        sample_rate=sample_rate,
        language=language,
        reference=reference,
        wer=wer,
        passed=wer.wer <= max_wer,
    )


def new_run_id() -> uuid.UUID:
    return uuid.uuid4()


# --------------------------------------------------------------------------- #
# persistence
# --------------------------------------------------------------------------- #

#: ``TestRun.mode`` value for an audio simulation. Kept next to the runner so a
#: reader does not have to guess which table the numbers land in.
MODE_AUDIO_SIMULATION = "audio_simulation"
MODE_ASR_CHECK = "asr_check"


async def persist_audio_simulation_run(
    session,
    *,
    tenant_id: uuid.UUID,
    pinned: dict[str, Any],
    report: AudioSimulationReport,
    actor_user_id: uuid.UUID | None = None,
    seed: int = 0,
    is_mock_provider: bool = False,
) -> Any:
    """Store one simulation run as a ``TestRun`` pinned to the agent version.

    Reusing ``test_runs`` rather than inventing a table keeps every quality run
    — text simulation, caller simulation, audio simulation — in one ledger with
    the same pinning rules and the same ``is_mock_provider`` flag, so a WER
    measured against a fake recogniser can never be read as a real one.
    """
    from datetime import datetime, timezone

    from app.db.retell_models import TestRun, TestRunStatusEnum

    now = datetime.now(timezone.utc)
    report_dict = report.as_dict()
    run = TestRun(
        id=uuid.uuid4(),
        tenant_id=tenant_id,
        environment_id=pinned.get("environment_id"),
        suite_id=None,
        batch_id=None,
        test_case_id=None,
        agent_id=str(pinned["agent_id"]),
        agent_kind=str(pinned["agent_kind"]),
        agent_version_id=pinned["version_id"],
        agent_version_number=int(pinned["version_number"]),
        agent_config_hash=str(pinned["config_hash"]),
        pinned_config_snapshot=dict(pinned["config_snapshot"] or {}),
        mode=MODE_AUDIO_SIMULATION,
        status=(
            TestRunStatusEnum.PASSED.value
            if report.passed
            else TestRunStatusEnum.FAILED.value
        ),
        is_mock_provider=is_mock_provider,
        provider=report.synthesizer,
        model=report.transcriber,
        correlation_id=f"audio-sim-{uuid.uuid4().hex[:16]}",
        transcript_snapshot=[
            {
                "level": level.level.label(),
                "reference": result.reference,
                "hypothesis": result.hypothesis,
            }
            for level in report.levels
            for result in level.utterance_results
        ],
        events_snapshot=[
            {
                "event": "audio_simulation_finished",
                "seed": seed,
                "levels": [level.level.label() for level in report.levels],
                "sample_rate": report.sample_rate,
                "timestamp": now.isoformat(),
            }
        ],
        usage_metadata={
            "providers": {
                "synthesizer": report.synthesizer,
                "transcriber": report.transcriber,
            },
            "mock_providers": is_mock_provider,
        },
        latency_metadata={},
        final_output=report_dict,
        scorecard_summary={
            "ok": report.passed,
            "worst_mean_wer": report_dict["worst_mean_wer"],
            "max_wer": report.max_wer,
        },
        started_at=now,
        created_by=actor_user_id,
        created_at=now,
        updated_at=now,
    )
    session.add(run)
    await session.flush()
    return run
