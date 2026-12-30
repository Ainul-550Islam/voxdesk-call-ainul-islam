"""P30 — every selectable speech provider is a real Pipecat service, and it round-trips.

What is proven here:

* Each selectable STT provider builds a Pipecat `STTService`, and each selectable TTS provider
  builds a Pipecat `TTSService`. No stand-in class remains in the provider modules.
* A provider that is discontinued, or whose package is missing, refuses to build and is not
  reported as configured.
* Audio in gives a transcript out (Soniox, AssemblyAI, OpenAI Whisper) and text in gives audio out
  (Cartesia, OpenAI). The fakes replace only the network: a fake WebSocket or an `httpx` route. The
  Pipecat service classes, their frame handling and their wire messages run for real.

Azure and Google round trips replace the SDK client classes (`SpeechRecognizer`, `SpeechSynthesizer`,
`SpeechAsyncClient`, `TextToSpeechAsyncClient`) and keep Pipecat's service classes.

Deepgram STT and TTS and ElevenLabs TTS round trips replace only the SDK client, the httpx route, or
the WebSocket, and keep Pipecat's service classes.

Not covered here, and therefore not claimed: Local Whisper. It is unavailable in this environment
(`faster_whisper` is not installed) and is proven only as refused. Real keys are needed for the rest.
"""

from __future__ import annotations

import asyncio
import base64
import importlib.util
import json
from types import SimpleNamespace

import httpx
import pytest
import respx
import websockets
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from pipecat.frames.frames import (
    EndFrame,
    InputAudioRawFrame,
    InterimTranscriptionFrame,
    TranscriptionFrame,
    TTSAudioRawFrame,
    TTSSpeakFrame,
    TTSStoppedFrame,
)
from pipecat.pipeline.pipeline import Pipeline
from pipecat.pipeline.runner import PipelineRunner
from pipecat.pipeline.task import PipelineTask
from pipecat.processors.frame_processor import FrameDirection, FrameProcessor
from pipecat.services.stt_service import STTService
from pipecat.services.tts_service import TTSService
from pipecat.tests.utils import SleepFrame
from websockets.protocol import State

from app.agent.providers import (
    ProviderNotConfigured,
    build_stt_provider,
    build_tts_provider,
    list_provider_catalog,
)
from app.agent.providers import stt_providers, tts_providers

STT_SELECTABLE = ("deepgram", "assemblyai", "openai_whisper", "azure", "google", "soniox")
TTS_SELECTABLE = ("elevenlabs", "openai", "deepgram", "cartesia", "azure", "google")


@pytest.fixture
def service_account_file(tmp_path) -> str:
    """A real-format service-account file. Google parses it, so it must hold a real RSA key."""
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    pem = key.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption(),
    ).decode()
    info = {
        "type": "service_account",
        "project_id": "vd-test-project",
        "private_key_id": "test-key-id",
        "private_key": pem,
        "client_email": "voxdesk-test@vd-test-project.iam.gserviceaccount.com",
        "client_id": "100000000000000000000",
        "token_uri": "https://oauth2.googleapis.com/token",
    }
    path = tmp_path / "service-account.json"
    path.write_text(json.dumps(info))
    return str(path)


@pytest.fixture
def creds(service_account_file):
    return SimpleNamespace(
        deepgram_api_key="dg-test",
        assemblyai_api_key="aai-test",
        openai_api_key="sk-test",
        google_application_credentials=service_account_file,
        soniox_api_key="sx-test",
        azure_speech_key="az-test",
        azure_speech_region="eastus",
        cartesia_api_key="ca-test",
        elevenlabs_api_key="el-test",
        elevenlabs_voice_id="21m00Tcm4TlvDq8ikWAM",
    )


def _pcm_frame(seconds: float = 0.5, rate: int = 8000) -> InputAudioRawFrame:
    return InputAudioRawFrame(
        audio=b"\x01\x00" * int(rate * seconds), sample_rate=rate, num_channels=1
    )


class _Collector(FrameProcessor):
    """Last stage of the test pipeline: keeps every downstream frame it sees."""

    def __init__(self) -> None:
        super().__init__()
        self.frames: list = []

    async def process_frame(self, frame, direction: FrameDirection):
        await super().process_frame(frame, direction)
        if direction == FrameDirection.DOWNSTREAM:
            self.frames.append(frame)
        await self.push_frame(frame, direction)


async def _run_until(processor: FrameProcessor, frames: list, done, timeout: float = 10.0) -> list:
    """Like `_run_through`, but stop as soon as `done(frames_so_far)` is true, then cancel.

    Used where a service's drain-on-EndFrame path is not what the test is about: the audio has
    already arrived, and the test checks it, not how the pipeline shuts down.
    """
    sink = _Collector()
    task = PipelineTask(Pipeline([processor, sink]), cancel_on_idle_timeout=False)

    async def feed() -> None:
        await asyncio.sleep(0.01)
        for frame in frames:
            await task.queue_frame(frame)

    async def watch() -> None:
        loop = asyncio.get_running_loop()
        deadline = loop.time() + timeout
        while not done(sink.frames) and loop.time() < deadline:
            await asyncio.sleep(0.02)
        await task.cancel()

    await asyncio.gather(PipelineRunner().run(task), feed(), watch())
    return sink.frames


async def _run_through(processor: FrameProcessor, frames: list) -> list:
    """Run `processor` in a real Pipecat pipeline and return the frames that come out.

    `run_test` in Pipecat 0.0.94 only returns frames when the caller lists the expected types, so
    this collects them directly. A `SleepFrame` in `frames` pauses the feed, which lets a reply
    arrive before the end of the pipeline.
    """
    sink = _Collector()
    task = PipelineTask(Pipeline([processor, sink]), cancel_on_idle_timeout=False)

    async def feed() -> None:
        await asyncio.sleep(0.01)
        for frame in frames:
            if isinstance(frame, SleepFrame):
                await asyncio.sleep(frame.sleep)
            else:
                await task.queue_frame(frame)
        await task.queue_frame(EndFrame())

    await asyncio.gather(PipelineRunner().run(task), feed())
    return sink.frames


# ---------------------------------------------------------------------------
# The stand-ins are gone, and every selectable provider builds a real service.
# ---------------------------------------------------------------------------


def test_the_pass_through_adapters_no_longer_exist() -> None:
    assert not hasattr(stt_providers, "AdapterSTTService")
    assert not hasattr(tts_providers, "AdapterTTSService")
    assert not hasattr(stt_providers, "SonioxSTTProvider")


@pytest.mark.parametrize("provider", STT_SELECTABLE)
def test_every_selectable_stt_provider_builds_a_pipecat_service(provider, creds) -> None:
    svc = build_stt_provider(provider, configured_settings=creds)
    assert isinstance(svc, STTService), f"{provider} built {type(svc).__name__}"
    assert getattr(svc, "provider", None) == provider


@pytest.mark.parametrize("provider", TTS_SELECTABLE)
def test_every_selectable_tts_provider_builds_a_pipecat_service(provider, creds) -> None:
    svc = build_tts_provider(provider, configured_settings=creds)
    assert isinstance(svc, TTSService), f"{provider} built {type(svc).__name__}"
    assert getattr(svc, "provider", None) == provider


def test_the_catalog_marks_exactly_the_buildable_providers_as_configured(creds) -> None:
    rows = list_provider_catalog(configured_settings=creds)
    configured = {(r["category"], r["provider"]) for r in rows if r["configured"]}
    for provider in STT_SELECTABLE:
        assert ("stt", provider) in configured, provider
    for provider in TTS_SELECTABLE:
        assert ("tts", provider) in configured, provider
    assert ("tts", "playht") not in configured


# ---------------------------------------------------------------------------
# Providers that cannot be served refuse, and the catalog does not offer them.
# ---------------------------------------------------------------------------


def test_playht_is_refused_because_the_vendor_shut_the_service_down(creds) -> None:
    with pytest.raises(ProviderNotConfigured, match="shut down"):
        build_tts_provider("playht", configured_settings=creds)
    row = next(
        r for r in list_provider_catalog(configured_settings=creds) if r["provider"] == "playht"
    )
    assert row["configured"] is False
    assert row["unavailable_reason"]


def test_a_missing_package_makes_the_provider_unselectable(creds, monkeypatch) -> None:
    real_find_spec = importlib.util.find_spec
    monkeypatch.setattr(
        importlib.util,
        "find_spec",
        lambda name, *a, **k: None if name == "faster_whisper" else real_find_spec(name, *a, **k),
    )
    monkeypatch.setenv("WHISPER_LOCAL_ENABLED", "1")
    with pytest.raises(ProviderNotConfigured, match="faster_whisper"):
        build_stt_provider("whisper_local", configured_settings=creds)
    row = next(
        r
        for r in list_provider_catalog(configured_settings=creds)
        if r["provider"] == "whisper_local"
    )
    assert row["configured"] is False


def test_deepgram_is_told_the_audio_is_8khz_pcm16_not_mulaw(creds, monkeypatch) -> None:
    """The transports hand STT 8 kHz PCM16 (Twilio's mu-law is decoded before STT). Telling Deepgram
    `mulaw` would misread every frame, so the encoding must be `linear16` on both builder paths."""
    import app.agent.stt as stt_module

    svc = build_stt_provider("deepgram", configured_settings=creds, sample_rate=8000)
    assert svc._settings["encoding"] == "linear16"
    assert svc._settings["sample_rate"] == 8000

    # The default path for a tenant without a runtime STT override: `app.agent.stt.build_stt`.
    monkeypatch.setattr(
        stt_module,
        "settings",
        SimpleNamespace(deepgram_api_key="dg-test", deepgram_model="nova-3"),
    )
    legacy = stt_module.build_stt(SimpleNamespace(language="en-US"))
    assert legacy._settings["encoding"] == "linear16"
    assert legacy._settings["sample_rate"] == 8000


def test_google_refuses_an_api_key_that_is_not_a_service_account_file(tmp_path) -> None:
    settings = SimpleNamespace(google_application_credentials=str(tmp_path / "missing.json"))
    with pytest.raises(ProviderNotConfigured, match="service-account JSON file"):
        build_stt_provider("google", configured_settings=settings)
    with pytest.raises(ProviderNotConfigured, match="service-account JSON file"):
        build_tts_provider("google", configured_settings=settings)


def test_the_cartesia_default_is_the_pinned_snapshot_and_reaches_the_service(creds) -> None:
    svc = build_tts_provider("cartesia", configured_settings=creds, sample_rate=8000)
    assert svc.model_name == "sonic-3.6-2026-08-27"
    pinned = build_tts_provider(
        "cartesia", model="sonic-3.6-2026-08-27", configured_settings=creds, sample_rate=8000
    )
    assert pinned.model_name == "sonic-3.6-2026-08-27"


def test_a_retired_cartesia_model_is_refused(creds) -> None:
    with pytest.raises(ProviderNotConfigured, match="does not offer model 'sonic-2'"):
        build_tts_provider("cartesia", model="sonic-2", configured_settings=creds)


def test_a_retired_assemblyai_model_name_is_refused(creds) -> None:
    with pytest.raises(ProviderNotConfigured, match="does not offer model 'universal-2'"):
        build_stt_provider("assemblyai", model="universal-2", configured_settings=creds)


# ---------------------------------------------------------------------------
# Audio in gives a transcript out. Only the WebSocket is replaced.
# ---------------------------------------------------------------------------


class _FakeSonioxSocket:
    """Soniox answers each audio chunk with one finalized utterance, then the `<end>` marker."""

    state = State.OPEN

    def __init__(self) -> None:
        self.sent: list[object] = []
        self._inbox: asyncio.Queue = asyncio.Queue()

    async def send(self, data) -> None:
        self.sent.append(data)
        if data == "":
            # Stop recording: the server closes the connection after its last messages.
            await self._inbox.put(None)
        if isinstance(data, bytes):
            await self._inbox.put(
                json.dumps(
                    {
                        "tokens": [
                            {"text": "Hello", "is_final": True},
                            {"text": " there", "is_final": True},
                            {"text": "<end>", "is_final": True},
                        ]
                    }
                )
            )

    async def close(self) -> None:
        await self._inbox.put(None)

    def __aiter__(self):
        return self

    async def __anext__(self):
        item = await self._inbox.get()
        if item is None:
            raise StopAsyncIteration
        return item


async def test_soniox_audio_in_gives_a_transcript_out(monkeypatch, creds) -> None:
    import pipecat.services.soniox.stt as soniox_module

    sockets: list[_FakeSonioxSocket] = []

    async def fake_connect(url, **_kwargs):
        ws = _FakeSonioxSocket()
        sockets.append(ws)
        return ws

    monkeypatch.setattr(soniox_module, "websocket_connect", fake_connect)
    svc = build_stt_provider("soniox", configured_settings=creds, sample_rate=8000)

    # A real stream delivers tokens while audio is still flowing. The pause lets the receive task
    # read the reply before the pipeline closes, as it would on a live call.
    frames = [_pcm_frame(), SleepFrame(sleep=0.2)]
    down = await _run_through(svc, frames)

    texts = [f.text for f in down if isinstance(f, TranscriptionFrame)]
    assert texts == ["Hello there"]
    config = json.loads(sockets[0].sent[0])
    assert config["model"] == "stt-rt-v6"
    assert config["audio_format"] == "pcm_s16le"
    assert config["sample_rate"] == 8000


class _FakeAssemblyAISocket:
    """AssemblyAI answers audio with one end-of-turn Turn message and acknowledges Terminate."""

    state = State.OPEN

    def __init__(self) -> None:
        self.sent: list[object] = []
        self._inbox: asyncio.Queue = asyncio.Queue()
        self._turn_sent = False

    async def send(self, data) -> None:
        self.sent.append(data)
        if isinstance(data, bytes) and not self._turn_sent:
            # One utterance: the first audio chunk ends the turn, later chunks add nothing.
            self._turn_sent = True
            await self._inbox.put(
                json.dumps(
                    {
                        "type": "Turn",
                        "turn_order": 0,
                        "turn_is_formatted": True,
                        "end_of_turn": True,
                        "end_of_turn_confidence": 0.99,
                        "transcript": "Book a cleaning for Tuesday.",
                        "words": [],
                    }
                )
            )
        elif isinstance(data, str) and "Terminate" in data:
            await self._inbox.put(
                json.dumps(
                    {
                        "type": "Termination",
                        "audio_duration_seconds": 0.5,
                        "session_duration_seconds": 0.6,
                    }
                )
            )
            await self._inbox.put(None)

    async def recv(self):
        item = await self._inbox.get()
        if item is None:
            raise websockets.exceptions.ConnectionClosedOK(None, None)
        return item

    async def close(self) -> None:
        await self._inbox.put(None)


async def test_assemblyai_audio_in_gives_a_transcript_out(monkeypatch, creds) -> None:
    import pipecat.services.assemblyai.stt as aai_module

    sockets: list[_FakeAssemblyAISocket] = []
    urls: list[str] = []

    async def fake_connect(url, **_kwargs):
        urls.append(url)
        ws = _FakeAssemblyAISocket()
        sockets.append(ws)
        return ws

    monkeypatch.setattr(aai_module, "websocket_connect", fake_connect)
    svc = build_stt_provider("assemblyai", configured_settings=creds, sample_rate=8000)

    frames = [_pcm_frame(), SleepFrame(sleep=0.2)]
    down = await _run_through(svc, frames)

    texts = [f.text for f in down if isinstance(f, TranscriptionFrame)]
    assert texts == ["Book a cleaning for Tuesday."]
    # The URL is what goes on the wire: the current realtime model, PCM16, 8 kHz.
    assert "speech_model=assemblyai-stt-3-7-realtime-agent" in urls[0]
    assert "encoding=pcm_s16le" in urls[0]
    assert "sample_rate=8000" in urls[0]


@respx.mock(assert_all_called=True)
async def test_openai_whisper_audio_in_gives_a_transcript_out(creds, respx_mock) -> None:
    route = respx_mock.post("https://api.openai.com/v1/audio/transcriptions").mock(
        return_value=httpx.Response(200, json={"text": "Good morning."})
    )
    svc = build_stt_provider("openai_whisper", configured_settings=creds, sample_rate=8000)

    wav = b"RIFF" + b"\x00" * 40 + b"\x01\x00" * 800
    frames = [f async for f in svc.run_stt(wav)]

    assert route.called
    texts = [f.text for f in frames if isinstance(f, TranscriptionFrame)]
    assert texts == ["Good morning."]


# ---------------------------------------------------------------------------
# Text in gives audio out. Only the WebSocket or HTTP transport is replaced.
# ---------------------------------------------------------------------------


class _FakeCartesiaSocket:
    """Cartesia answers each transcript with a PCM chunk for its context, then `done`."""

    state = State.OPEN

    def __init__(self) -> None:
        self.sent: list[str] = []
        self._inbox: asyncio.Queue = asyncio.Queue()

    async def send(self, data: str) -> None:
        self.sent.append(data)
        msg = json.loads(data)
        context_id = msg["context_id"]
        if msg.get("transcript"):
            # The text: answer with one audio chunk for this context.
            pcm = b"\x02\x00" * 800
            await self._inbox.put(
                json.dumps(
                    {
                        "type": "chunk",
                        "context_id": context_id,
                        "data": base64.b64encode(pcm).decode(),
                        "status_code": 206,
                        "done": False,
                    }
                )
            )
        if msg.get("continue") is False:
            # The empty closing message ends the context: the server says `done`.
            await self._inbox.put(
                json.dumps(
                    {"type": "done", "context_id": context_id, "status_code": 200, "done": True}
                )
            )

    async def close(self) -> None:
        await self._inbox.put(None)

    def __aiter__(self):
        return self

    async def __anext__(self):
        item = await self._inbox.get()
        if item is None:
            raise StopAsyncIteration
        return item


async def test_cartesia_text_in_gives_audio_out(monkeypatch, creds) -> None:
    import pipecat.services.cartesia.tts as cartesia_module

    sockets: list[_FakeCartesiaSocket] = []

    async def fake_connect(url, **_kwargs):
        ws = _FakeCartesiaSocket()
        sockets.append(ws)
        return ws

    monkeypatch.setattr(cartesia_module, "websocket_connect", fake_connect)
    svc = build_tts_provider("cartesia", configured_settings=creds, sample_rate=8000)

    down = await _run_until(
        svc,
        [TTSSpeakFrame(text="Your visit is confirmed.")],
        done=lambda fs: any(isinstance(f, TTSAudioRawFrame) for f in fs),
    )

    audio = [f for f in down if isinstance(f, TTSAudioRawFrame)]
    assert audio, "no audio frame came out of the Cartesia service"
    # Pipecat appends its own silence after the provider's chunk, so check that the chunk is there.
    assert b"\x02\x00" * 800 in b"".join(f.audio for f in audio)
    texts = [json.loads(m) for m in sockets[0].sent]
    text_msg = next(m for m in texts if m.get("transcript"))
    assert text_msg["transcript"] == "Your visit is confirmed."
    assert text_msg["model_id"] == "sonic-3.6-2026-08-27"


@respx.mock(assert_all_called=True)
async def test_openai_tts_text_in_gives_audio_out(creds, respx_mock) -> None:
    pcm = b"\x03\x00" * 1200
    route = respx_mock.post("https://api.openai.com/v1/audio/speech").mock(
        return_value=httpx.Response(200, content=pcm, headers={"content-type": "audio/pcm"})
    )
    svc = build_tts_provider("openai", configured_settings=creds, sample_rate=24000)

    down = await _run_through(svc, [TTSSpeakFrame(text="Hello.")])

    assert route.called
    audio = b"".join(f.audio for f in down if isinstance(f, TTSAudioRawFrame))
    assert audio == pcm


# ---------------------------------------------------------------------------
# Azure and Google: the SDK client classes are replaced; Pipecat's service classes run for real.
# ---------------------------------------------------------------------------


class _Signal:
    """Minimal stand-in for the Speech SDK's event signal: `connect(handler)` and `fire(event)`."""

    def __init__(self) -> None:
        self._handlers: list = []

    def connect(self, handler) -> None:
        self._handlers.append(handler)

    def fire(self, event) -> None:
        for handler in list(self._handlers):
            handler(event)


class _AzureAudioBus:
    """Records the bytes Pipecat writes to the Speech SDK's push stream, and tells the recognizer."""

    def __init__(self) -> None:
        self.written = 0
        self.recognizer = None


def _make_azure_stream_class(bus: _AzureAudioBus):
    from azure.cognitiveservices.speech.audio import PushAudioInputStream

    class _RecordingPushStream(PushAudioInputStream):
        """The real SDK stream class. Each write is counted, then the recognizer is told."""

        def write(self, data):
            bus.written += len(data)
            super().write(data)
            if bus.recognizer is not None:
                bus.recognizer.on_audio(bus.written)

    return _RecordingPushStream


class _FakeAzureRecognizer:
    """Stands in for the Speech SDK's `SpeechRecognizer` (network only). It recognizes once it has
    heard a quarter second of audio, the way the service returns a result after speech."""

    THRESHOLD_BYTES = 4000  # 0.25 s of 8 kHz 16-bit mono

    def __init__(self, speech_config, audio_config=None, bus: _AzureAudioBus | None = None) -> None:
        from azure.cognitiveservices.speech import ResultReason

        self.speech_config = speech_config
        self.recognizing = _Signal()
        self.recognized = _Signal()
        self._bus = bus
        self._reason = ResultReason
        self._interim_sent = False
        self._final_sent = False
        self.stopped = False
        bus.recognizer = self

    def start_continuous_recognition_async(self):
        return None

    def stop_continuous_recognition_async(self):
        self.stopped = True
        return None

    def on_audio(self, total: int) -> None:
        if not self._interim_sent and total > 0:
            self._interim_sent = True
            self.recognizing.fire(
                SimpleNamespace(
                    result=SimpleNamespace(
                        reason=self._reason.RecognizingSpeech, text="hello", language="en-US"
                    )
                )
            )
        if not self._final_sent and total >= self.THRESHOLD_BYTES:
            self._final_sent = True
            self.recognized.fire(
                SimpleNamespace(
                    result=SimpleNamespace(
                        reason=self._reason.RecognizedSpeech,
                        text="hello from azure",
                        language="en-US",
                    )
                )
            )


async def test_azure_audio_in_gives_a_transcript_out(monkeypatch, creds) -> None:
    import pipecat.services.azure.stt as azure_stt

    bus = _AzureAudioBus()
    monkeypatch.setattr(azure_stt, "PushAudioInputStream", _make_azure_stream_class(bus))
    monkeypatch.setattr(
        azure_stt,
        "SpeechRecognizer",
        lambda speech_config, audio_config: _FakeAzureRecognizer(
            speech_config, audio_config, bus=bus
        ),
    )
    svc = build_stt_provider("azure", configured_settings=creds, sample_rate=8000)
    assert isinstance(svc, azure_stt.AzureSTTService)

    frames = await _run_until(
        svc,
        [_pcm_frame(0.5, 8000)],
        done=lambda fs: any(isinstance(f, TranscriptionFrame) for f in fs),
    )
    texts = [f.text for f in frames if isinstance(f, TranscriptionFrame)]
    assert texts == ["hello from azure"]
    assert bus.written == 8000  # 0.5 s of 8 kHz PCM16 mono: every byte reached the SDK stream
    assert any(isinstance(f, InterimTranscriptionFrame) for f in frames)


class _FakeAzureSynthesizer:
    """Stands in for the Speech SDK's `SpeechSynthesizer` (network only)."""

    instances: list = []

    def __init__(self, speech_config, audio_config=None) -> None:
        self.speech_config = speech_config
        self.synthesizing = _Signal()
        self.synthesis_completed = _Signal()
        self.synthesis_canceled = _Signal()
        self.ssml: list[str] = []
        _FakeAzureSynthesizer.instances.append(self)

    def speak_ssml_async(self, ssml: str):
        from azure.cognitiveservices.speech import ResultReason

        self.ssml.append(ssml)
        pcm = b"\x02\x00" * 1200
        for start in range(0, len(pcm), 960):
            self.synthesizing.fire(
                SimpleNamespace(
                    result=SimpleNamespace(
                        reason=ResultReason.SynthesizingAudio, audio_data=pcm[start : start + 960]
                    )
                )
            )
        self.synthesis_completed.fire(
            SimpleNamespace(result=SimpleNamespace(reason=ResultReason.SynthesizingAudioCompleted))
        )
        return None


async def test_azure_text_in_gives_audio_out(monkeypatch, creds) -> None:
    import pipecat.services.azure.tts as azure_tts

    _FakeAzureSynthesizer.instances.clear()
    monkeypatch.setattr(azure_tts, "SpeechSynthesizer", _FakeAzureSynthesizer)
    svc = build_tts_provider("azure", configured_settings=creds, sample_rate=8000)
    assert isinstance(svc, azure_tts.AzureTTSService)

    frames = await _run_until(
        svc,
        [TTSSpeakFrame("Your appointment is confirmed.")],
        done=lambda fs: any(isinstance(f, TTSStoppedFrame) for f in fs),
    )
    audio = b"".join(f.audio for f in frames if isinstance(f, TTSAudioRawFrame))
    assert audio == b"\x02\x00" * 1200
    synth = _FakeAzureSynthesizer.instances[-1]
    assert synth.ssml, "the service must send SSML to the SDK"
    assert "Your appointment is confirmed." in synth.ssml[0]
    assert svc._voice_id in synth.ssml[0]


class _FakeSpeechAsyncClient:
    """Stands in for `google.cloud.speech_v2.SpeechAsyncClient` (network only)."""

    instances: list = []

    def __init__(self, credentials=None, client_options=None) -> None:
        self.credentials = credentials
        self.requests: list = []
        _FakeSpeechAsyncClient.instances.append(self)

    async def streaming_recognize(self, requests):
        return self._responses(requests)

    async def _responses(self, requests):
        from google.cloud.speech_v2.types import cloud_speech

        heard = 0
        async for request in requests:
            self.requests.append(request)
            if request.audio:
                heard += len(request.audio)
                if heard >= 4000:
                    yield cloud_speech.StreamingRecognizeResponse(
                        results=[
                            cloud_speech.StreamingRecognitionResult(
                                alternatives=[
                                    cloud_speech.SpeechRecognitionAlternative(
                                        transcript="hello from google", confidence=0.9
                                    )
                                ],
                                is_final=True,
                            )
                        ]
                    )
                    return


async def test_google_audio_in_gives_a_transcript_out(monkeypatch, creds) -> None:
    import pipecat.services.google.stt as google_stt
    from google.cloud.speech_v2.types import cloud_speech

    _FakeSpeechAsyncClient.instances.clear()
    monkeypatch.setattr(google_stt.speech_v2, "SpeechAsyncClient", _FakeSpeechAsyncClient)
    svc = build_stt_provider("google", configured_settings=creds, sample_rate=8000)
    assert isinstance(svc, google_stt.GoogleSTTService)

    frames = await _run_until(
        svc,
        [_pcm_frame(0.5, 8000)],
        done=lambda fs: any(isinstance(f, TranscriptionFrame) for f in fs),
    )
    texts = [f.text for f in frames if isinstance(f, TranscriptionFrame)]
    assert texts == ["hello from google"]

    client = _FakeSpeechAsyncClient.instances[-1]
    config_request = client.requests[0]
    assert config_request.recognizer.endswith("/recognizers/_")
    assert config_request.recognizer.startswith("projects/vd-test-project/")
    explicit = config_request.streaming_config.config.explicit_decoding_config
    assert explicit.encoding == cloud_speech.ExplicitDecodingConfig.AudioEncoding.LINEAR16
    assert explicit.sample_rate_hertz == 8000
    assert explicit.audio_channel_count == 1
    assert config_request.streaming_config.config.model == svc._settings["model"]
    assert (
        list(config_request.streaming_config.config.language_codes)
        == svc._settings["language_codes"]
    )


class _FakeTextToSpeechClient:
    """Stands in for `google.cloud.texttospeech_v1.TextToSpeechAsyncClient` (network only).

    `GoogleTTSService` is Pipecat's streaming class, so the fake implements `streaming_synthesize`.
    """

    instances: list = []

    def __init__(self, credentials=None, **_kwargs) -> None:
        self.requests: list = []
        _FakeTextToSpeechClient.instances.append(self)

    async def streaming_synthesize(self, requests):
        return self._responses(requests)

    async def _responses(self, requests):
        from google.cloud import texttospeech_v1

        async for request in requests:
            self.requests.append(request)
        pcm = b"\x03\x00" * 900
        # Two responses, as the streaming service sends them.
        for part in (pcm[: len(pcm) // 2], pcm[len(pcm) // 2 :]):
            yield texttospeech_v1.StreamingSynthesizeResponse(audio_content=part)


async def test_google_text_in_gives_audio_out(monkeypatch, creds) -> None:
    import pipecat.services.google.tts as google_tts
    from google.cloud import texttospeech_v1

    _FakeTextToSpeechClient.instances.clear()
    monkeypatch.setattr(
        google_tts.texttospeech_v1, "TextToSpeechAsyncClient", _FakeTextToSpeechClient
    )
    svc = build_tts_provider("google", configured_settings=creds, sample_rate=8000)
    assert isinstance(svc, google_tts.GoogleTTSService)

    frames = await _run_until(
        svc,
        [TTSSpeakFrame("Please hold for one moment.")],
        done=lambda fs: any(isinstance(f, TTSStoppedFrame) for f in fs),
    )
    audio = b"".join(f.audio for f in frames if isinstance(f, TTSAudioRawFrame))
    assert audio == b"\x03\x00" * 900

    client = _FakeTextToSpeechClient.instances[-1]
    config_request, text_request = client.requests[0], client.requests[1]
    assert text_request.input.text == "Please hold for one moment."
    streaming_audio = config_request.streaming_config.streaming_audio_config
    assert streaming_audio.audio_encoding == texttospeech_v1.AudioEncoding.PCM
    assert streaming_audio.sample_rate_hertz == 8000
    assert config_request.streaming_config.voice.name == svc._voice_id


# ---------------------------------------------------------------------------
# Deepgram STT, Deepgram TTS and ElevenLabs TTS: the last three selectable providers.
# ---------------------------------------------------------------------------


class _FakeDeepgramConnection:
    """Stands in for the Deepgram SDK's live listen socket (network only)."""

    def __init__(self) -> None:
        self.handlers: dict = {}
        self.started_with: dict | None = None
        self.received = 0
        self.fired = False
        self.finished = False

    def on(self, event, handler) -> None:
        self.handlers[event] = handler

    async def start(self, options=None, addons=None) -> bool:
        self.started_with = options
        return True

    async def is_connected(self) -> bool:
        return True

    async def send(self, data) -> None:
        from deepgram import LiveTranscriptionEvents

        self.received += len(data)
        if self.received >= 4000 and not self.fired:
            self.fired = True
            result = SimpleNamespace(
                is_final=True,
                channel=SimpleNamespace(
                    alternatives=[SimpleNamespace(transcript="hello from deepgram", languages=[])]
                ),
            )
            await self.handlers[LiveTranscriptionEvents.Transcript](self, result=result)

    async def finish(self) -> None:
        self.finished = True


class _FakeDeepgramClient:
    """Stands in for `deepgram.DeepgramClient` (network only)."""

    instances: list = []

    def __init__(self, api_key, config=None) -> None:
        self.api_key = api_key
        self.connection = _FakeDeepgramConnection()
        self.listen = SimpleNamespace(
            asyncwebsocket=SimpleNamespace(v=lambda version: self.connection)
        )
        _FakeDeepgramClient.instances.append(self)


async def test_deepgram_audio_in_gives_a_transcript_out(monkeypatch, creds) -> None:
    import pipecat.services.deepgram.stt as deepgram_stt

    _FakeDeepgramClient.instances.clear()
    monkeypatch.setattr(deepgram_stt, "DeepgramClient", _FakeDeepgramClient)
    svc = build_stt_provider("deepgram", configured_settings=creds, sample_rate=8000)
    assert isinstance(svc, deepgram_stt.DeepgramSTTService)

    frames = await _run_until(
        svc,
        [_pcm_frame(0.5, 8000)],
        done=lambda fs: any(isinstance(f, TranscriptionFrame) for f in fs),
    )
    texts = [f.text for f in frames if isinstance(f, TranscriptionFrame)]
    assert texts == ["hello from deepgram"]

    connection = _FakeDeepgramClient.instances[-1].connection
    # The live options Deepgram receives describe the audio we send: 8 kHz PCM16, not mu-law.
    assert connection.started_with["encoding"] == "linear16"
    assert connection.started_with["sample_rate"] == 8000
    assert connection.received == 8000


async def test_deepgram_text_in_gives_audio_out(monkeypatch, creds) -> None:
    import httpx
    import respx

    pcm = b"\x05\x00" * 800
    with respx.mock(assert_all_called=True) as mock_http:
        route = mock_http.post(url__startswith="https://api.deepgram.com/v1/speak").mock(
            return_value=httpx.Response(200, content=pcm)
        )
        svc = build_tts_provider("deepgram", configured_settings=creds, sample_rate=8000)
        frames = await _run_until(
            svc,
            [TTSSpeakFrame("Your visit is confirmed.")],
            done=lambda fs: any(isinstance(f, TTSStoppedFrame) for f in fs),
        )

    audio = b"".join(f.audio for f in frames if isinstance(f, TTSAudioRawFrame))
    assert audio == pcm
    request = route.calls.last.request
    query = request.url.params
    assert query["encoding"] == "linear16"
    assert query["sample_rate"] == "8000"
    assert query["container"] == "none"
    assert query["model"] == svc._voice_id
    assert json.loads(request.content) == {"text": "Your visit is confirmed."}


class _FakeElevenLabsSocket:
    """ElevenLabs answers each text message with base64 PCM for its context, then `isFinal`."""

    state = State.OPEN

    def __init__(self) -> None:
        self.sent: list[str] = []
        self._inbox: asyncio.Queue = asyncio.Queue()

    async def send(self, data: str) -> None:
        self.sent.append(data)
        msg = json.loads(data)
        context_id = msg.get("context_id")
        if msg.get("text", "").strip():
            pcm = b"\x04\x00" * 800
            await self._inbox.put(
                json.dumps(
                    {
                        "contextId": context_id,
                        "audio": base64.b64encode(pcm).decode(),
                        "isFinal": False,
                    }
                )
            )
        if msg.get("flush") or msg.get("close_context"):
            await self._inbox.put(json.dumps({"contextId": context_id, "isFinal": True}))

    async def close(self) -> None:
        await self._inbox.put(None)

    def __aiter__(self):
        return self

    async def __anext__(self):
        item = await self._inbox.get()
        if item is None:
            raise StopAsyncIteration
        return item


async def test_elevenlabs_text_in_gives_audio_out(monkeypatch, creds) -> None:
    import pipecat.services.elevenlabs.tts as elevenlabs_tts

    sockets: list[tuple[str, dict, _FakeElevenLabsSocket]] = []

    async def fake_connect(url, **kwargs):
        ws = _FakeElevenLabsSocket()
        sockets.append((url, kwargs.get("additional_headers") or {}, ws))
        return ws

    monkeypatch.setattr(elevenlabs_tts, "websocket_connect", fake_connect)
    svc = build_tts_provider("elevenlabs", configured_settings=creds, sample_rate=8000)
    assert isinstance(svc, elevenlabs_tts.ElevenLabsTTSService)

    frames = await _run_until(
        svc,
        [TTSSpeakFrame("Your visit is confirmed.")],
        done=lambda fs: any(isinstance(f, TTSAudioRawFrame) for f in fs),
    )
    audio = b"".join(f.audio for f in frames if isinstance(f, TTSAudioRawFrame))
    assert b"\x04\x00" * 800 in audio

    url, headers, ws = sockets[0]
    assert "/v1/text-to-speech/" in url
    assert f"model_id={svc.model_name}" in url
    assert "output_format=pcm_8000" in url
    assert headers.get("xi-api-key") == "el-test"
    messages = [json.loads(m) for m in ws.sent]
    init = messages[0]
    assert init["text"] == " " and "context_id" in init
    text_msg = next(m for m in messages if m.get("text", "").strip())
    assert text_msg["text"].strip() == "Your visit is confirmed."
    assert text_msg["context_id"] == init["context_id"]
