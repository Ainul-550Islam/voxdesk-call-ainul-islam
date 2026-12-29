"""Audio simulation: real mixing and real WER maths, with a scripted recogniser.

What is real here and what is not, stated plainly:

* **real** — the noise generators, the SNR mixer, the WER implementation, the
  runner's level loop, and the refusal when no recogniser is configured;
* **fake** — the TTS voice and the ASR model, because a test cannot own a
  provider. The fakes are not dumb stubs: the synthesizer emits audio whose
  amplitude encodes which line it is, and the transcriber recovers that line and
  then measures the actual noise floor in the silent tail of the clip it was
  handed. So the degradation a test observes is a consequence of the mixture the
  runner really produced, not of a hard-coded table.

The last two tests drive the HTTP route, including the 503 that stops a run from
reporting a WER that was never measured.
"""
from __future__ import annotations

import io
import math
import struct
import wave

import pytest

from app.services import audio_simulation_service as sim

SAMPLE_RATE = 8000


# --------------------------------------------------------------------------- #
# helpers
# --------------------------------------------------------------------------- #


def _tone(seconds: float, amplitude: float, *, sample_rate: int = SAMPLE_RATE) -> bytes:
    count = int(seconds * sample_rate)
    return struct.pack("<" + "h" * count, *([int(amplitude * 32767)] * count))


def _silence(seconds: float, *, sample_rate: int = SAMPLE_RATE) -> bytes:
    return b"\x00\x00" * int(seconds * sample_rate)


def _rms(pcm: bytes) -> float:
    count = len(pcm) // 2
    if not count:
        return 0.0
    samples = struct.unpack("<" + "h" * count, pcm)
    return math.sqrt(sum((value / 32768.0) ** 2 for value in samples) / count)


def _wav(pcm: bytes, *, sample_rate: int = SAMPLE_RATE) -> bytes:
    buffer = io.BytesIO()
    with wave.open(buffer, "wb") as handle:
        handle.setnchannels(1)
        handle.setsampwidth(2)
        handle.setframerate(sample_rate)
        handle.writeframes(pcm)
    return buffer.getvalue()


class ScriptedVoice:
    """Fake TTS: an amplitude-coded preamble, a body, then a silent tail.

    The tail matters — it is the window in which the fake recogniser can measure
    how much noise the runner actually added.
    """

    name = "scripted_voice"

    def __init__(self) -> None:
        self.calls: list[tuple[str, str, str, int]] = []
        self._index: dict[str, int] = {}

    def index_of(self, text: str) -> int:
        return self._index.setdefault(text, len(self._index) + 1)

    async def synthesize(
        self, text: str, *, voice: str, language: str, sample_rate: int
    ) -> bytes:
        self.calls.append((text, voice, language, sample_rate))
        index = self.index_of(text)
        preamble = _tone(0.05, 0.20 + 0.10 * index, sample_rate=sample_rate)
        body = _tone(0.40, 0.05, sample_rate=sample_rate)
        tail = _silence(0.10, sample_rate=sample_rate)
        return preamble + body + tail


class ScriptedEar:
    """Fake ASR: recovers the line, measures the noise floor, degrades by SNR."""

    name = "scripted_ear"

    def __init__(self, voice: ScriptedVoice, lines: dict[int, str]) -> None:
        self._voice = voice
        self._lines = lines
        self.seen: list[tuple[int, float]] = []   # (utterance index, estimated SNR dB)

    async def transcribe(self, pcm: bytes, *, sample_rate: int, language: str) -> str:
        window = int(0.04 * sample_rate)
        head = struct.unpack("<" + "h" * window, pcm[: window * 2])
        amplitude = sum(abs(value) for value in head) / window / 32768.0

        index = round((amplitude - 0.20) / 0.10)
        reference = self._lines.get(index, "")

        # The fake knows exactly what the synthesizer emitted, so it can derive
        # the clip's own RMS instead of assuming a level: preamble at
        # 0.20+0.10*index for 50 ms, body at 0.05 for 400 ms, 100 ms of
        # silence. SNR is then measured against *this* clip's energy, which is
        # the service's documented definition.
        preamble_amp = 0.20 + 0.10 * index
        total_samples = 0.05 * sample_rate + 0.40 * sample_rate + 0.10 * sample_rate
        speech_rms = math.sqrt(
            (preamble_amp**2 * 0.05 * sample_rate + 0.05**2 * 0.40 * sample_rate)
            / total_samples
        )

        tail_start = max(0, len(pcm) // 2 - int(0.08 * sample_rate))
        tail_samples = struct.unpack("<" + "h" * (len(pcm) // 2 - tail_start), pcm[tail_start * 2 :])
        noise_rms = math.sqrt(
            sum((value / 32768.0) ** 2 for value in tail_samples) / max(1, len(tail_samples))
        )
        snr_db = 60.0 if noise_rms <= 0 else 20 * math.log10(speech_rms / noise_rms)
        self.seen.append((index, snr_db))

        words = reference.split()
        if snr_db >= 18:
            return reference
        if snr_db >= 8:
            return " ".join(words[:-1])          # one word lost
        return " ".join(words[:-2])              # two words lost


def _adapters(script: list[str]) -> tuple[sim.Adapters, ScriptedVoice, ScriptedEar]:
    voice = ScriptedVoice()
    lines = {voice.index_of(text): text for text in script}
    ear = ScriptedEar(voice, lines)
    return sim.Adapters(synthesizer=voice, transcriber=ear, mock=True), voice, ear


# --------------------------------------------------------------------------- #
# WER
# --------------------------------------------------------------------------- #


def test_an_identical_transcript_is_zero_wer() -> None:
    result = sim.word_error_rate("I will call you tomorrow", "I will call you tomorrow")
    assert result.wer == 0.0
    assert (result.substitutions, result.deletions, result.insertions) == (0, 0, 0)
    assert result.reference_words == 5


def test_one_wrong_word_is_one_substitution() -> None:
    result = sim.word_error_rate("call me tomorrow", "call me tonight")
    assert result.substitutions == 1
    assert result.deletions == 0
    assert result.insertions == 0
    assert result.wer == pytest.approx(1 / 3)


def test_a_dropped_word_is_a_deletion_and_an_extra_word_is_an_insertion() -> None:
    deletion = sim.word_error_rate("your refund is approved today", "your refund is approved")
    assert (deletion.deletions, deletion.insertions, deletion.substitutions) == (1, 0, 0)

    insertion = sim.word_error_rate("your refund is approved", "your refund is approved today")
    assert (insertion.insertions, insertion.deletions, insertion.substitutions) == (1, 0, 0)


def test_punctuation_and_case_do_not_count_as_errors() -> None:
    result = sim.word_error_rate("Your refund is approved.", "your refund is approved")
    assert result.wer == 0.0


def test_bengali_digits_and_currency_words_are_folded() -> None:
    """৳4,500 spoken back as "৪৫০০ টাকা" is the same claim, not a misspelling."""
    result = sim.word_error_rate("দাম ৳৪৫০০ টাকা", "দাম 4500 taka")
    assert result.wer == 0.0


def test_an_empty_hypothesis_is_a_total_loss_not_a_perfect_score() -> None:
    result = sim.word_error_rate("your refund is approved", "   ")
    assert result.wer == 1.0
    assert result.deletions == 4
    assert result.hypothesis_words == 0


def test_an_empty_reference_is_refused() -> None:
    with pytest.raises(ValueError):
        sim.word_error_rate("   ", "anything")


# --------------------------------------------------------------------------- #
# noise and mixing
# --------------------------------------------------------------------------- #


def test_the_clean_bed_is_digital_silence() -> None:
    pcm = sim.synthesize_noise(sim.NoiseKind.CLEAN, seconds=0.5)
    assert set(pcm) == {0}
    assert len(pcm) == int(0.5 * SAMPLE_RATE) * 2


def test_a_generated_bed_is_deterministic_for_a_seed_and_varies_across_seeds() -> None:
    first = sim.synthesize_noise("cafe", seconds=0.5, seed=7)
    again = sim.synthesize_noise("cafe", seconds=0.5, seed=7)
    other = sim.synthesize_noise("cafe", seconds=0.5, seed=8)
    assert first == again
    assert first != other


def test_every_bed_carries_audible_energy() -> None:
    for kind in (sim.NoiseKind.OFFICE, sim.NoiseKind.STREET, sim.NoiseKind.CAFE, sim.NoiseKind.CALL_CENTER):
        assert 0.01 < _rms(sim.synthesize_noise(kind, seconds=0.4)) < 0.2, kind


def test_an_unknown_bed_is_refused() -> None:
    with pytest.raises(ValueError):
        sim.synthesize_noise("volcano", seconds=0.1)


@pytest.mark.parametrize("snr_db", [20.0, 10.0, 5.0, 0.0, -5.0])
def test_the_mixture_really_sits_at_the_requested_snr(snr_db: float) -> None:
    speech = _tone(0.5, 0.20)
    noise = sim.synthesize_noise("street", seconds=0.5, seed=3)
    mixed = sim.mix_at_snr(speech, noise, snr_db)

    # Subtract the speech back out: what is left is the noise the mixer added,
    # so its level can be compared with the request instead of being trusted.
    speech_samples = struct.unpack("<" + "h" * (len(speech) // 2), speech)
    mixed_samples = struct.unpack("<" + "h" * (len(mixed) // 2), mixed)
    residual = [m - s for m, s in zip(mixed_samples, speech_samples)]
    residual_rms = math.sqrt(sum((r / 32768.0) ** 2 for r in residual) / len(residual))

    measured = 20 * math.log10(_rms(speech) / residual_rms)
    assert measured == pytest.approx(snr_db, abs=1.5)


def test_mixing_speech_with_nothing_returns_the_speech() -> None:
    speech = _tone(0.2, 0.1)
    assert sim.mix_at_snr(speech, b"", 10.0) == speech


def test_silent_speech_is_refused_because_wer_over_silence_means_nothing() -> None:
    with pytest.raises(ValueError):
        sim.mix_at_snr(_silence(0.2), sim.synthesize_noise("cafe", seconds=0.2), 10.0)


# --------------------------------------------------------------------------- #
# the runner
# --------------------------------------------------------------------------- #


async def test_each_noise_level_gets_its_own_wer_and_the_levels_degrade() -> None:
    adapters, voice, ear = _adapters(
        ["your refund will arrive on Tuesday", "the price is four thousand five hundred taka"]
    )
    runner = sim.AudioSimulationRunner(adapters, max_wer=0.9)
    report = await runner.run(
        [
            sim.Utterance(text="your refund will arrive on Tuesday"),
            sim.Utterance(text="the price is four thousand five hundred taka", language="en-IN"),
        ],
        levels=[
            sim.NoiseLevel(kind=sim.NoiseKind.CLEAN),
            sim.NoiseLevel(kind=sim.NoiseKind.CAFE, snr_db=15.0),
            sim.NoiseLevel(kind=sim.NoiseKind.STREET, snr_db=5.0),
        ],
    )

    assert [level.level.label() for level in report.levels] == ["clean", "cafe@15dB", "street@5dB"]
    clean, quiet, loud = report.levels
    assert clean.mean_wer == 0.0
    assert 0.0 < quiet.mean_wer < loud.mean_wer
    assert report.worst_mean_wer == loud.mean_wer
    assert report.passed is True          # generous threshold on purpose
    assert report.clean_mean_wer == 0.0

    # The recogniser saw the language the utterance asked for, not a default.
    assert voice.calls[1][2] == "en-IN"
    # Six transcriptions: two utterances at three levels.
    assert len(ear.seen) == 6


async def test_a_strict_threshold_turns_the_same_run_into_a_failure() -> None:
    adapters, _, _ = _adapters(["I will call you back tomorrow morning at eleven"])
    runner = sim.AudioSimulationRunner(adapters, max_wer=0.01)
    report = await runner.run(
        [sim.Utterance(text="I will call you back tomorrow morning at eleven")],
        levels=[sim.NoiseLevel(kind=sim.NoiseKind.CALL_CENTER, snr_db=0.0)],
    )
    assert report.passed is False
    assert report.worst_mean_wer > 0.01


async def test_the_report_is_serialisable_and_carries_the_four_wer_numbers() -> None:
    adapters, _, _ = _adapters(["your order shipped yesterday"])
    report = await sim.AudioSimulationRunner(adapters).run(
        [sim.Utterance(text="your order shipped yesterday")],
        levels=[sim.NoiseLevel(kind=sim.NoiseKind.OFFICE, snr_db=12.0)],
    )
    payload = report.as_dict()
    assert payload["ok"] is True
    level = payload["levels"][0]
    assert level["level"] == "office@12dB"
    assert set(level["utterances"][0]) >= {
        "reference",
        "hypothesis",
        "wer",
        "substitutions",
        "deletions",
        "insertions",
    }
    assert payload["synthesizer"] == "scripted_voice"
    assert payload["transcriber"] == "scripted_ear"


async def test_a_provider_failure_is_reported_on_its_level_not_faked_as_a_zero() -> None:
    class DiesOnSecondLevel(ScriptedEar):
        async def transcribe(self, pcm: bytes, *, sample_rate: int, language: str) -> str:
            if len(self.seen) >= 1:
                raise sim.SimulationUnavailable("ASR rate limit")
            return await super().transcribe(pcm, sample_rate=sample_rate, language=language)

    voice = ScriptedVoice()
    ear = DiesOnSecondLevel(voice, {1: "your refund is approved"})
    report = await sim.AudioSimulationRunner(
        sim.Adapters(synthesizer=voice, transcriber=ear, mock=True)
    ).run(
        [sim.Utterance(text="your refund is approved")],
        levels=[
            sim.NoiseLevel(kind=sim.NoiseKind.CLEAN),
            sim.NoiseLevel(kind=sim.NoiseKind.CAFE, snr_db=15.0),
        ],
    )
    assert report.levels[0].error == ""
    assert "rate limit" in report.levels[1].error
    assert report.passed is False           # an error is never a pass


async def test_the_runner_refuses_an_impossible_configuration() -> None:
    adapters, _, _ = _adapters(["hello"])
    with pytest.raises(ValueError):
        sim.AudioSimulationRunner(adapters, sample_rate=44100)
    with pytest.raises(ValueError):
        sim.AudioSimulationRunner(adapters, max_wer=0.0)
    with pytest.raises(ValueError):
        await sim.AudioSimulationRunner(adapters).run([], levels=[sim.NoiseLevel("clean")])


# --------------------------------------------------------------------------- #
# the ASR transcription check
# --------------------------------------------------------------------------- #


async def test_an_uploaded_clip_is_transcribed_and_scored_against_a_reference() -> None:
    voice = ScriptedVoice()
    reference = "my appointment is on Friday"
    ear = ScriptedEar(voice, {1: reference})
    voice.index_of(reference)
    clip = await voice.synthesize(reference, voice="", language="en-US", sample_rate=SAMPLE_RATE)

    check = await sim.check_transcription(
        _wav(clip),
        language="en-US",
        reference=reference,
        adapters=sim.Adapters(synthesizer=voice, transcriber=ear, mock=True),
    )
    assert check.transcript == reference
    assert check.wer is not None and check.wer.wer == 0.0
    assert check.passed is True


async def test_an_uploaded_clip_without_a_reference_gets_no_verdict() -> None:
    voice = ScriptedVoice()
    ear = ScriptedEar(voice, {1: "whatever was said"})
    voice.index_of("whatever was said")
    clip = await voice.synthesize("whatever was said", voice="", language="en-US", sample_rate=SAMPLE_RATE)

    check = await sim.check_transcription(
        _wav(clip),
        adapters=sim.Adapters(synthesizer=voice, transcriber=ear, mock=True),
    )
    assert check.wer is None
    assert check.passed is None      # no reference, no verdict
    assert check.transcript


async def test_an_empty_upload_is_refused() -> None:
    with pytest.raises(ValueError):
        await sim.check_transcription(_wav(b""), adapters=sim.Adapters(ScriptedVoice(), ScriptedEar(ScriptedVoice(), {})))


# --------------------------------------------------------------------------- #
# configuration: no key, no number
# --------------------------------------------------------------------------- #


def test_the_resolver_refuses_without_a_recogniser(monkeypatch) -> None:
    from app.core.config import settings

    monkeypatch.setattr(sim, "_override", None)
    monkeypatch.setattr(settings, "deepgram_api_key", "")
    with pytest.raises(sim.SimulationUnavailable) as excinfo:
        sim.resolve_adapters(configured_settings=settings)
    assert "DEEPGRAM_API_KEY" in str(excinfo.value)
    assert excinfo.value.status_code == 503


def test_the_resolver_builds_the_documented_deepgram_pair(monkeypatch) -> None:
    from app.core.config import settings

    monkeypatch.setattr(sim, "_override", None)
    monkeypatch.setattr(settings, "deepgram_api_key", "dg-test-key")
    adapters = sim.resolve_adapters(configured_settings=settings)
    assert adapters.synthesizer.name == "deepgram_speak"
    assert adapters.transcriber.name == "deepgram_listen"
    assert adapters.mock is False


def test_the_tts_request_uses_linear16_wav_at_the_asked_sample_rate(monkeypatch) -> None:
    """A TTS call that returned MP3 could not be mixed as PCM, so the encoding
    parameters are part of the contract, not a preference."""
    captured: dict[str, object] = {}

    class FakeResponse:
        status_code = 200
        content = _wav(_tone(0.1, 0.2))

    class FakeClient:
        def __init__(self, *args, **kwargs):
            captured["client_kwargs"] = kwargs

        async def __aenter__(self):
            return self

        async def __aexit__(self, *exc):
            return False

        async def post(self, url, *, params=None, headers=None, json=None, content=None):
            captured.update(url=url, params=params, headers=headers, json=json)
            return FakeResponse()

    monkeypatch.setattr(sim.httpx, "AsyncClient", FakeClient)
    synth = sim.DeepgramSynthesizer(api_key="dg-test-key")
    pcm = __import__("asyncio").run(
        synth.synthesize("hello", voice="aura-2-thalia-en", language="en-US", sample_rate=8000)
    )

    assert pcm                          # PCM, not a URL and not an MP3
    assert captured["url"].endswith("/v1/speak")
    assert captured["params"] == {
        "model": "aura-2-thalia-en",
        "encoding": "linear16",
        "container": "wav",
        "sample_rate": "8000",
    }
    assert captured["headers"]["Authorization"] == "Token dg-test-key"
    assert captured["json"] == {"text": "hello"}


# --------------------------------------------------------------------------- #
# the HTTP surface — reachable, tenant-scoped, and honest about its limits
# --------------------------------------------------------------------------- #


@pytest.fixture()
def wired_adapters():
    """Install the scripted pair for the duration of one test, then restore."""
    adapters, voice, ear = _adapters(["your refund will arrive on Tuesday"])

    def install() -> tuple[sim.Adapters, ScriptedVoice, ScriptedEar]:
        sim.set_audio_adapters(adapters)
        return adapters, voice, ear

    yield install
    sim.set_audio_adapters(None)


async def test_the_route_refuses_to_run_without_a_recogniser(client, owner_a, monkeypatch):
    from app.core.config import settings
    from tests.conftest import auth_headers

    sim.set_audio_adapters(None)
    monkeypatch.setattr(settings, "deepgram_api_key", "")
    headers = await auth_headers(client, owner_a)

    response = await client.post(
        "/api/v1/testing/audio-simulations/run",
        headers=headers,
        json={
            "agent_id": "anything",
            "agent_version_number": 1,
            "utterances": [{"text": "hello"}],
        },
    )

    assert response.status_code == 503
    assert "DEEPGRAM_API_KEY" in response.text


async def test_a_run_is_persisted_and_readable_back_within_the_tenant(
    client, owner_a, tenant_a, wired_adapters
):
    from tests.conftest import auth_headers
    from tests.e2e._support import create_published_voice_agent

    wired_adapters()
    headers = await auth_headers(client, owner_a)
    agent, published, _version = await create_published_voice_agent(
        client, headers, name="Audio Simulation Agent"
    )

    response = await client.post(
        "/api/v1/testing/audio-simulations/run",
        headers=headers,
        json={
            "agent_id": agent["agent_id"],
            "agent_version_number": published["version"],
            "utterances": [{"text": "your refund will arrive on Tuesday"}],
            "levels": [
                {"kind": "clean"},
                {"kind": "cafe", "snr_db": 15.0},
            ],
            "max_wer": 0.5,
        },
    )

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["report"]["levels"][0]["level"] == "clean"
    assert body["report"]["levels"][1]["level"] == "cafe@15dB"
    assert body["run"]["mode"] == "audio_simulation"
    # A run driven by scripted adapters must be labelled as such, forever.
    assert body["run"]["is_mock_provider"] is True
    run_id = body["run"]["id"]

    fetched = await client.get(f"/api/v1/testing/audio-simulations/{run_id}", headers=headers)
    assert fetched.status_code == 200
    assert fetched.json()["report"]["worst_mean_wer"] == body["report"]["worst_mean_wer"]


async def test_another_tenant_cannot_read_the_run(client, owner_a, owner_b, wired_adapters):
    from tests.conftest import auth_headers
    from tests.e2e._support import create_published_voice_agent

    wired_adapters()
    owner_a_headers = await auth_headers(client, owner_a)

    agent, published, _version = await create_published_voice_agent(
        client, owner_a_headers, name="Audio Simulation Cross Tenant"
    )
    created = await client.post(
        "/api/v1/testing/audio-simulations/run",
        headers=owner_a_headers,
        json={
            "agent_id": agent["agent_id"],
            "agent_version_number": published["version"],
            "utterances": [{"text": "your refund will arrive on Tuesday"}],
            "levels": [{"kind": "clean"}],
        },
    )
    assert created.status_code == 200, created.text
    run_id = created.json()["run"]["id"]

    other = await auth_headers(client, owner_b)
    response = await client.get(f"/api/v1/testing/audio-simulations/{run_id}", headers=other)
    assert response.status_code == 404


async def test_an_uploaded_clip_that_is_not_base64_is_a_422(client, owner_a, wired_adapters):
    from tests.conftest import auth_headers
    from tests.e2e._support import create_published_voice_agent

    wired_adapters()
    headers = await auth_headers(client, owner_a)
    agent, published, _version = await create_published_voice_agent(
        client, headers, name="ASR Check Agent"
    )

    response = await client.post(
        "/api/v1/testing/audio-simulations/transcription-check",
        headers=headers,
        json={
            "agent_id": agent["agent_id"],
            "agent_version_number": published["version"],
            "audio_b64": "!!!not base64!!!",
        },
    )
    assert response.status_code == 422
