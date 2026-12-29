"""P30: real Pipecat providers, fail-closed configuration, and audio codecs.

All provider traffic in this module is mocked.  These tests prove the service
classes and wire/audio contracts without requiring credentials or network access.
"""
from __future__ import annotations

import asyncio
import io
import json
import struct
import wave
from types import SimpleNamespace

import pytest
from pipecat.frames.frames import StartFrame, TTSStoppedFrame, TTSAudioRawFrame
from pipecat.processors.frame_processor import FrameProcessor
from pipecat.services.openai.tts import OpenAITTSService
from websockets.protocol import State

from app.agent.errors import ProviderInvalidRequestError, UnsupportedProviderFeatureError
from app.agent.providers import registry as registry_module
from app.agent.providers.registry import (
    ProviderNotConfigured,
    list_provider_catalog,
    require_provider_configured,
)
from app.agent.providers.stt_providers import build_stt_provider
from app.agent.providers.tts_providers import build_tts_provider
from app.core.config import settings


_PROVIDER_ENV = (
    "DEEPGRAM_API_KEY",
    "ASSEMBLYAI_API_KEY",
    "OPENAI_API_KEY",
    "AZURE_SPEECH_KEY",
    "AZURE_SPEECH_REGION",
    "SONIOX_API_KEY",
    "ELEVENLABS_API_KEY",
    "CARTESIA_API_KEY",
    "MINIMAX_API_KEY",
    "MINIMAX_GROUP_ID",
    "FISH_AUDIO_API_KEY",
    "FISH_AUDIO_REFERENCE_ID",
    "GOOGLE_CREDENTIALS_JSON",
    "GOOGLE_APPLICATION_CREDENTIALS",
    "GOOGLE_API_KEY",
    "PLAYHT_API_KEY",
    "PLAYHT_USER_ID",
    "WHISPER_LOCAL_ENABLED",
)


@pytest.fixture(autouse=True)
def _clear_provider_environment(monkeypatch):
    for name in _PROVIDER_ENV:
        monkeypatch.delenv(name, raising=False)


@pytest.fixture(scope="module")
def google_credentials_json() -> str:
    # Pipecat's Google clients require a service-account private key at
    # construction time.  Generate a throwaway key; no token is requested.
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric import rsa

    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    private_key = key.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption(),
    ).decode()
    return json.dumps(
        {
            "type": "service_account",
            "project_id": "voxdesk-test",
            "private_key": private_key,
            "client_email": "test@voxdesk-test.iam.gserviceaccount.com",
            "client_id": "1",
            "token_uri": "https://oauth2.googleapis.com/token",
        }
    )


def _configured_settings(google_json: str) -> SimpleNamespace:
    return SimpleNamespace(
        deepgram_api_key="dg-test",
        assemblyai_api_key="aa-test",
        openai_api_key="sk-test",
        azure_speech_key="azure-test",
        azure_speech_region="eastus",
        soniox_api_key="sx-test",
        elevenlabs_api_key="el-test",
        elevenlabs_voice_id="el-voice",
        cartesia_api_key="cartesia-test",
        minimax_api_key="mm-test",
        minimax_group_id="group-test",
        fish_audio_api_key="fish-test",
        fish_audio_reference_id="fish-reference",
        google_credentials_json=google_json,
        google_cloud_location="global",
    )


async def _start_service(service, *, sample_rate: int = 8000):
    """Set up a real processor without replacing any provider method."""
    from pipecat.clocks.system_clock import SystemClock
    from pipecat.frames.frames import StartFrame
    from pipecat.processors.frame_processor import FrameDirection, FrameProcessorSetup
    from pipecat.utils.asyncio.task_manager import TaskManager, TaskManagerParams

    manager = TaskManager()
    manager.setup(TaskManagerParams(loop=asyncio.get_running_loop()))
    service._enable_direct_mode = True
    await service.setup(
        FrameProcessorSetup(clock=SystemClock(), task_manager=manager)
    )
    await service.process_frame(
        StartFrame(
            audio_in_sample_rate=sample_rate,
            audio_out_sample_rate=sample_rate,
        ),
        FrameDirection.DOWNSTREAM,
    )
    return manager


async def _stop_service(service, manager) -> None:
    from pipecat.frames.frames import EndFrame
    from pipecat.processors.frame_processor import FrameDirection

    try:
        await service.process_frame(EndFrame(), FrameDirection.DOWNSTREAM)
    finally:
        await service.cleanup()
        tasks = [task for task in manager.current_tasks() if not task.done()]
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)


def _capture_frames(service) -> list:
    """Observe real push-frame events; no provider method is replaced."""
    frames = []

    def capture(_service, frame):
        frames.append(frame)
    service.add_event_handler("on_after_push_frame", capture)
    return frames


async def _wait_for_frame(frames: list, frame_type, timeout: float = 2.0):
    async def wait():
        while True:
            for frame in frames:
                if isinstance(frame, frame_type):
                    return frame
            await asyncio.sleep(0.01)
    return await asyncio.wait_for(wait(), timeout=timeout)


def test_missing_credentials_and_disabled_providers_fail_closed(monkeypatch):
    empty = SimpleNamespace()
    for category, builder in (("stt", build_stt_provider), ("tts", build_tts_provider)):
        for provider in (
            "deepgram", "assemblyai", "openai_whisper", "azure", "google", "soniox"
        ) if category == "stt" else (
            "elevenlabs", "openai", "deepgram", "cartesia", "minimax", "fish_audio", "azure", "google"
        ):
            with pytest.raises(ProviderNotConfigured):
                builder(provider, configured_settings=empty)

    with pytest.raises(ProviderNotConfigured):
        build_tts_provider("playht", configured_settings=empty)
    with pytest.raises(ProviderNotConfigured):
        build_stt_provider("whisper_local", configured_settings=empty)

    # The Gemini key is not a Google Cloud Speech/TTS credential.
    google_only = SimpleNamespace(google_api_key="gemini-key")
    with pytest.raises(ProviderNotConfigured) as exc_info:
        build_stt_provider("google", configured_settings=google_only)
    assert exc_info.value.missing_env == ("GOOGLE_CREDENTIALS_JSON",)


def test_missing_distribution_is_reported(monkeypatch):
    configured = _configured_settings("{}")
    original_version = registry_module.metadata.version

    def missing_deepgram(name):
        if name == "deepgram-sdk":
            raise registry_module.metadata.PackageNotFoundError(name)
        return original_version(name)

    monkeypatch.setattr(registry_module.metadata, "version", missing_deepgram)
    with pytest.raises(ProviderNotConfigured) as exc_info:
        require_provider_configured(
            "stt", "deepgram", configured_settings=configured
        )
    assert exc_info.value.missing_distributions == ("deepgram-sdk",)


def test_catalog_marks_real_providers_and_playht_honestly(google_credentials_json):
    configured = _configured_settings(google_credentials_json)
    rows = {row["provider"]: row for row in list_provider_catalog("tts", configured_settings=configured)}
    assert rows["playht"]["implemented"] is False
    assert rows["playht"]["selectable"] is False
    assert rows["playht"]["status"] == "unimplemented"
    for provider in ("elevenlabs", "openai", "deepgram", "cartesia", "minimax", "fish_audio", "azure", "google"):
        assert rows[provider]["selectable"] is True, rows[provider]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "provider", ["deepgram", "assemblyai", "openai_whisper", "azure", "google", "soniox"]
)
async def test_stt_builders_return_real_pipecat_services(provider, google_credentials_json):
    service = build_stt_provider(provider, configured_settings=_configured_settings(google_credentials_json))
    assert isinstance(service, FrameProcessor)
    assert type(service).__module__.startswith(("pipecat.", "app.agent.providers."))
    if provider == "deepgram":
        assert service._settings["encoding"] == "linear16"
    if provider == "assemblyai":
        assert service._connection_params.encoding == "pcm_s16le"
        assert service._connection_params.sample_rate == 8000


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "provider", ["elevenlabs", "openai", "deepgram", "cartesia", "minimax", "fish_audio", "azure", "google"]
)
async def test_tts_builders_return_real_pipecat_services(provider, google_credentials_json):
    service = build_tts_provider(provider, configured_settings=_configured_settings(google_credentials_json))
    assert isinstance(service, FrameProcessor)
    assert type(service).__module__.startswith(("pipecat.", "app.agent.providers.", "app.agent.tts"))
    if provider == "minimax":
        await service._session.close()


@pytest.mark.asyncio
async def test_openai_whisper_stt_audio_to_transcript_with_fake_sdk(monkeypatch, google_credentials_json):
    from pipecat.frames.frames import TranscriptionFrame

    service = build_stt_provider(
        "openai_whisper", configured_settings=_configured_settings(google_credentials_json)
    )
    received = []

    async def fake_create(**kwargs):
        received.append(kwargs)
        return SimpleNamespace(text="hello from Whisper")

    # This is the SDK's network operation, not the Pipecat STT service method.
    monkeypatch.setattr(service._client.audio.transcriptions, "create", fake_create)
    audio = b"RIFF-test-audio"
    frames = [frame async for frame in service.run_stt(audio)]
    transcripts = [frame for frame in frames if isinstance(frame, TranscriptionFrame)]
    assert [frame.text for frame in transcripts] == ["hello from Whisper"]
    assert received[0]["file"][1] == audio


@pytest.mark.asyncio
async def test_elevenlabs_stt_audio_to_transcript_with_fake_http(monkeypatch, google_credentials_json):
    from pipecat.frames.frames import TranscriptionFrame

    service = build_stt_provider(
        "elevenlabs", configured_settings=_configured_settings(google_credentials_json)
    )

    class Response:
        status = 200

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return None

        async def json(self):
            return {"text": "hello from ElevenLabs", "language_code": "eng"}

        async def text(self):
            return ""

    def fake_post(url, **kwargs):
        assert url.endswith("/v1/speech-to-text")
        return Response()

    monkeypatch.setattr(service._session, "post", fake_post)
    try:
        frames = [frame async for frame in service.run_stt(b"RIFF-test-audio")]
        transcripts = [frame for frame in frames if isinstance(frame, TranscriptionFrame)]
        assert [frame.text for frame in transcripts] == ["hello from ElevenLabs"]
    finally:
        await service._session.close()


@pytest.mark.asyncio
async def test_deepgram_stt_audio_to_transcript_with_fake_websocket(monkeypatch, google_credentials_json):
    from pipecat.frames.frames import AudioRawFrame, TranscriptionFrame
    from pipecat.processors.frame_processor import FrameDirection

    service = build_stt_provider(
        "deepgram", configured_settings=_configured_settings(google_credentials_json)
    )

    class Connection:
        def __init__(self):
            self.callbacks = []
            self.sent = []
            self.connected = False

        def on(self, _event, callback):
            self.callbacks.append(callback)

        async def start(self, **kwargs):
            self.connected = True
            return True

        async def send(self, audio):
            self.sent.append(audio)
            result = SimpleNamespace(
                is_final=True,
                channel=SimpleNamespace(alternatives=[SimpleNamespace(
                    transcript="hello Deepgram", languages=[]
                )]),
            )
            await self.callbacks[0](result=result)

        async def is_connected(self):
            return self.connected

        async def finish(self):
            self.connected = False

    connection = Connection()
    service._client = SimpleNamespace(
        listen=SimpleNamespace(asyncwebsocket=SimpleNamespace(v=lambda _version: connection))
    )
    frames = _capture_frames(service)
    manager = await _start_service(service)
    try:
        audio = b"\x01\x00" * 800
        await service.process_frame(
            AudioRawFrame(audio=audio, sample_rate=8000, num_channels=1),
            FrameDirection.DOWNSTREAM,
        )
        transcript = await _wait_for_frame(frames, TranscriptionFrame)
        assert transcript.text == "hello Deepgram"
        assert connection.sent == [audio]
    finally:
        await _stop_service(service, manager)


@pytest.mark.asyncio
async def test_assemblyai_stt_audio_to_transcript_with_fake_websocket(monkeypatch, google_credentials_json):
    import json

    from pipecat.frames.frames import AudioRawFrame, TranscriptionFrame
    from pipecat.processors.frame_processor import FrameDirection
    from websockets.protocol import State
    import pipecat.services.assemblyai.stt as assemblyai_module

    service = build_stt_provider(
        "assemblyai", configured_settings=_configured_settings(google_credentials_json)
    )

    class Socket:
        def __init__(self):
            self.state = State.OPEN
            self.sent = []
            self.messages = asyncio.Queue()

        async def send(self, value):
            self.sent.append(value)
            if isinstance(value, (bytes, bytearray)):
                await self.messages.put(json.dumps({
                    "type": "Turn",
                    "turn_order": 1,
                    "turn_is_formatted": True,
                    "end_of_turn": True,
                    "transcript": "hello AssemblyAI",
                    "end_of_turn_confidence": 1.0,
                    "words": [],
                }))
            elif isinstance(value, str) and "Terminate" in value:
                await self.messages.put(json.dumps({
                    "type": "Termination",
                    "audio_duration_seconds": 0.1,
                    "session_duration_seconds": 0.1,
                }))

        async def recv(self):
            from websockets.exceptions import ConnectionClosedOK

            value = await self.messages.get()
            if value is None:
                raise ConnectionClosedOK(None, None)
            return value

        def __aiter__(self):
            return self

        async def __anext__(self):
            from websockets.exceptions import ConnectionClosedOK

            try:
                return await self.recv()
            except ConnectionClosedOK:
                raise StopAsyncIteration

        async def close(self):
            self.state = State.CLOSED
            await self.messages.put(None)

    socket = Socket()

    async def fake_connect(*args, **kwargs):
        return socket

    monkeypatch.setattr(assemblyai_module, "websocket_connect", fake_connect)
    frames = _capture_frames(service)
    manager = await _start_service(service)
    try:
        audio = b"\x01\x00" * 400  # one 50 ms chunk at 8 kHz, PCM16 mono
        await service.process_frame(
            AudioRawFrame(audio=audio, sample_rate=8000, num_channels=1),
            FrameDirection.DOWNSTREAM,
        )
        transcript = await _wait_for_frame(frames, TranscriptionFrame)
        assert transcript.text == "hello AssemblyAI"
        assert audio in socket.sent
    finally:
        await _stop_service(service, manager)


@pytest.mark.asyncio
async def test_soniox_stt_audio_to_transcript_with_fake_websocket(monkeypatch, google_credentials_json):
    import json

    from pipecat.frames.frames import AudioRawFrame, TranscriptionFrame
    from pipecat.processors.frame_processor import FrameDirection
    from websockets.protocol import State
    import app.agent.providers.soniox_service as soniox_module

    service = build_stt_provider(
        "soniox", configured_settings=_configured_settings(google_credentials_json)
    )

    class Socket:
        def __init__(self):
            self.state = State.OPEN
            self.sent = []
            self.messages = asyncio.Queue()

        async def send(self, value):
            self.sent.append(value)
            if isinstance(value, (bytes, bytearray)):
                await self.messages.put(json.dumps({
                    "tokens": [
                        {"text": "hello ", "is_final": True},
                        {"text": "Soniox", "is_final": True},
                        {"text": "<end>", "is_final": True},
                    ]
                }))

        def __aiter__(self):
            return self

        async def __anext__(self):
            value = await self.messages.get()
            if value is None:
                raise StopAsyncIteration
            return value

        async def close(self):
            self.state = State.CLOSED
            await self.messages.put(None)

    socket = Socket()

    async def fake_connect(*args, **kwargs):
        return socket

    monkeypatch.setattr(soniox_module, "websocket_connect", fake_connect)
    frames = _capture_frames(service)
    manager = await _start_service(service)
    try:
        audio = b"\x01\x00" * 800
        await service.process_frame(
            AudioRawFrame(audio=audio, sample_rate=8000, num_channels=1),
            FrameDirection.DOWNSTREAM,
        )
        transcript = await _wait_for_frame(frames, TranscriptionFrame)
        assert transcript.text == "hello Soniox"
        assert audio in socket.sent
        config = json.loads(socket.sent[0])
        assert config["model"] == "stt-rt-v6"
        assert "api_key" not in config
    finally:
        await _stop_service(service, manager)
        await socket.close()


@pytest.mark.asyncio
async def test_azure_stt_audio_to_transcript_with_fake_recognizer(monkeypatch, google_credentials_json):
    from azure.cognitiveservices.speech import ResultReason
    from pipecat.frames.frames import AudioRawFrame, TranscriptionFrame
    from pipecat.processors.frame_processor import FrameDirection
    import pipecat.services.azure.stt as azure_module

    service = build_stt_provider(
        "azure", configured_settings=_configured_settings(google_credentials_json)
    )
    recognizers = []

    class Event:
        def __init__(self):
            self.handlers = []

        def connect(self, handler):
            self.handlers.append(handler)

    class Recognizer:
        def __init__(self, *, speech_config, audio_config):
            self.speech_config = speech_config
            self.audio_config = audio_config
            self.recognizing = Event()
            self.recognized = Event()
            recognizers.append(self)

        def start_continuous_recognition_async(self):
            return None

        def stop_continuous_recognition_async(self):
            return None

    monkeypatch.setattr(azure_module, "SpeechRecognizer", Recognizer)
    frames = _capture_frames(service)
    manager = await _start_service(service)
    try:
        from unittest.mock import Mock

        recognizer = recognizers[0]
        write = Mock(wraps=service._audio_stream.write)
        monkeypatch.setattr(service._audio_stream, "write", write)
        audio = b"\x01\x00" * 800
        await service.process_frame(
            AudioRawFrame(audio=audio, sample_rate=8000, num_channels=1),
            FrameDirection.DOWNSTREAM,
        )
        assert write.call_count == 1
        assert write.call_args.args == (audio,)
        event = SimpleNamespace(result=SimpleNamespace(
            reason=ResultReason.RecognizedSpeech,
            text="hello Azure",
            language="en-US",
        ))
        recognizer.recognized.handlers[0](event)
        transcript = await _wait_for_frame(frames, TranscriptionFrame)
        assert transcript.text == "hello Azure"
    finally:
        await _stop_service(service, manager)


@pytest.mark.asyncio
async def test_google_stt_audio_to_transcript_with_fake_streaming_client(monkeypatch, google_credentials_json):
    from types import SimpleNamespace as NS
    from pipecat.frames.frames import AudioRawFrame, TranscriptionFrame
    from pipecat.processors.frame_processor import FrameDirection

    service = build_stt_provider(
        "google", configured_settings=_configured_settings(google_credentials_json)
    )
    requests_seen = []

    class Client:
        async def streaming_recognize(self, *, requests):
            try:
                config = await anext(requests)
                audio_request = await anext(requests)
                requests_seen.extend([config, audio_request])

                async def responses():
                    yield NS(results=[NS(
                        alternatives=[NS(transcript="hello Google")],
                        is_final=True,
                    )])

                return responses()
            finally:
                await requests.aclose()

    service._client = Client()
    frames = _capture_frames(service)
    manager = await _start_service(service)
    try:
        audio = b"\x01\x00" * 800
        await service.process_frame(
            AudioRawFrame(audio=audio, sample_rate=8000, num_channels=1),
            FrameDirection.DOWNSTREAM,
        )
        transcript = await _wait_for_frame(frames, TranscriptionFrame)
        assert transcript.text == "hello Google"
        assert requests_seen[1].audio == audio
    finally:
        await _stop_service(service, manager)


class _Socket:
    def __init__(self):
        self.sent = []
        self.state = State.OPEN

    async def send(self, value):
        self.sent.append(value)

    async def close(self):
        self.state = State.CLOSED

    def __aiter__(self):
        return self

    async def __anext__(self):
        raise StopAsyncIteration


@pytest.mark.asyncio
async def test_soniox_uses_connection_auth_and_v6_pcm_config(monkeypatch, google_credentials_json):
    import app.agent.providers.soniox_service as soniox_module

    socket = _Socket()
    calls = []

    async def fake_connect(url, *, additional_headers=None, **kwargs):
        calls.append((url, additional_headers, kwargs))
        return socket

    monkeypatch.setattr(soniox_module, "websocket_connect", fake_connect)
    service = build_stt_provider("soniox", configured_settings=_configured_settings(google_credentials_json))
    # PipelineTask normally initializes this manager.  Use the event loop
    # directly for this isolated service lifecycle test.
    monkeypatch.setattr(
        service,
        "create_task",
        lambda coro, name=None: asyncio.create_task(coro, name=name),
    )
    await service.start(StartFrame(audio_in_sample_rate=8000, audio_out_sample_rate=8000))
    try:
        assert calls[0][1] == {"Authorization": "Bearer sx-test"}
        config = json.loads(socket.sent[0])
        assert config["model"] == "stt-rt-v6"
        assert config["audio_format"] == "pcm_s16le"
        assert config["sample_rate"] == 8000
        assert "api_key" not in config
        assert config["endpoint_sensitivity"] == 0.7
        assert config["max_endpoint_delay_ms"] == 1000
    finally:
        for task in (service._receive_task, service._keepalive_task):
            if task is not None:
                task.cancel()
        await asyncio.gather(
            *(task for task in (service._receive_task, service._keepalive_task) if task is not None),
            return_exceptions=True,
        )
        await socket.close()


@pytest.mark.asyncio
async def test_cartesia_uses_header_auth_and_current_voice_wire(monkeypatch, google_credentials_json):
    import app.agent.providers.cartesia_service as cartesia_module

    socket = _Socket()
    calls = []

    async def fake_connect(url, *, additional_headers=None, **kwargs):
        calls.append((url, additional_headers, kwargs))
        return socket

    monkeypatch.setattr(cartesia_module, "websocket_connect", fake_connect)
    service = build_tts_provider(
        "cartesia",
        voice_settings={"emotion": "excited"},
        configured_settings=_configured_settings(google_credentials_json),
    )
    await service._connect_websocket()
    assert calls[0][0].endswith("cartesia_version=2026-08-14")
    assert "cartesia-test" not in calls[0][0]
    assert calls[0][1] == {"X-API-Key": "cartesia-test"}

    service._sample_rate = 8000
    service._settings["output_format"]["sample_rate"] = 8000
    message = json.loads(service._build_msg("hello"))
    assert message["voice"] == "db6b0ed5-d5d3-463d-ae85-518a07d3c2b4"
    assert message["generation_config"]["emotion"] == "excited"
    assert message["output_format"]["encoding"] == "pcm_s16le"


def _fake_openai_tts_network(monkeypatch, chunks):
    """Replace only AsyncOpenAI's streaming speech response."""
    import pipecat.services.openai.tts as openai_tts_module

    class Response:
        status_code = 200

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return None

        async def iter_bytes(self, _chunk_size):
            for chunk in chunks:
                yield chunk

        async def text(self):
            return ""

    class SpeechResource:
        def __init__(self):
            self.with_streaming_response = self

        def create(self, **kwargs):
            return Response()

    class AudioResource:
        def __init__(self):
            self.speech = SpeechResource()

    class Client:
        def __init__(self, **kwargs):
            self.audio = AudioResource()

    monkeypatch.setattr(openai_tts_module, "AsyncOpenAI", lambda **kwargs: Client(**kwargs))


@pytest.mark.asyncio
async def test_elevenlabs_tts_text_to_audio_with_fake_websocket(monkeypatch, google_credentials_json):
    import base64

    from pipecat.frames.frames import TTSAudioRawFrame, TTSSpeakFrame
    from pipecat.processors.frame_processor import FrameDirection
    import pipecat.services.elevenlabs.tts as elevenlabs_module

    service = build_tts_provider(
        "elevenlabs",
        configured_settings=_configured_settings(google_credentials_json),
        voice_settings={"speed": 1.1},
    )
    payload = b"\x01\x00\x02\x00\x03\x00"

    class Socket:
        def __init__(self):
            self.state = State.OPEN
            self.sent = []
            self.messages = asyncio.Queue()

        async def send(self, value):
            message = json.loads(value)
            self.sent.append(message)
            if message.get("text") == "hello ElevenLabs":
                await self.messages.put(json.dumps({
                    "contextId": message["context_id"],
                    "audio": base64.b64encode(payload).decode("ascii"),
                }))

        def __aiter__(self):
            return self

        async def __anext__(self):
            value = await self.messages.get()
            if value is None:
                raise StopAsyncIteration
            return value

        async def close(self):
            self.state = State.CLOSED
            await self.messages.put(None)

    socket = Socket()

    async def fake_connect(*args, **kwargs):
        return socket

    monkeypatch.setattr(elevenlabs_module, "websocket_connect", fake_connect)
    frames = _capture_frames(service)
    manager = await _start_service(service)
    try:
        await service.process_frame(
            TTSSpeakFrame(text="hello ElevenLabs"), FrameDirection.DOWNSTREAM
        )
        audio_frame = await _wait_for_frame(frames, TTSAudioRawFrame)
        assert audio_frame.audio == payload
        text_messages = [item for item in socket.sent if item.get("text") == "hello ElevenLabs"]
        assert len(text_messages) == 1
        initial = next(item for item in socket.sent if item.get("text") == " ")
        assert initial["voice_settings"]["speed"] == 1.1
    finally:
        await _stop_service(service, manager)
        await socket.close()


@pytest.mark.asyncio
async def test_azure_tts_text_to_audio_with_fake_synthesizer(monkeypatch, google_credentials_json):
    from types import SimpleNamespace as NS
    from pipecat.frames.frames import TTSAudioRawFrame, TTSSpeakFrame
    from pipecat.processors.frame_processor import FrameDirection
    import pipecat.services.azure.tts as azure_tts_module

    service = build_tts_provider(
        "azure", configured_settings=_configured_settings(google_credentials_json)
    )
    payload = b"\x01\x00\x02\x00\x03\x00"
    synthesizers = []

    class Event:
        def __init__(self):
            self.handlers = []

        def connect(self, handler):
            self.handlers.append(handler)

    class Synthesizer:
        def __init__(self, *, speech_config, audio_config):
            self.speech_config = speech_config
            self.synthesizing = Event()
            self.synthesis_completed = Event()
            self.synthesis_canceled = Event()
            self.ssml = None
            synthesizers.append(self)

        def speak_ssml_async(self, ssml):
            self.ssml = ssml
            self.synthesizing.handlers[0](NS(result=NS(audio_data=payload)))
            self.synthesis_completed.handlers[0](NS(result=NS()))

    monkeypatch.setattr(azure_tts_module, "SpeechSynthesizer", Synthesizer)
    frames = _capture_frames(service)
    manager = await _start_service(service)
    try:
        await service.process_frame(
            TTSSpeakFrame(text="hello Azure TTS"), FrameDirection.DOWNSTREAM
        )
        audio_frame = await _wait_for_frame(frames, TTSAudioRawFrame)
        assert audio_frame.audio == payload
        assert "hello Azure TTS" in synthesizers[0].ssml
    finally:
        await _stop_service(service, manager)


@pytest.mark.asyncio
async def test_fish_audio_tts_text_to_audio_with_fake_websocket(monkeypatch, google_credentials_json):
    import ormsgpack

    from pipecat.frames.frames import TTSAudioRawFrame, TTSSpeakFrame
    from pipecat.processors.frame_processor import FrameDirection
    from websockets.protocol import State
    import pipecat.services.fish.tts as fish_module

    service = build_tts_provider(
        "fish_audio", configured_settings=_configured_settings(google_credentials_json)
    )
    payload = (b"\x01\x00\x02\x00" * 300)[:1200]

    class Socket:
        def __init__(self):
            self.state = State.OPEN
            self.sent = []
            self.messages = asyncio.Queue()

        async def send(self, value):
            self.sent.append(ormsgpack.unpackb(value))
            message = ormsgpack.unpackb(value)
            if message.get("event") == "text":
                await self.messages.put(ormsgpack.packb({
                    "event": "audio", "request_id": service._request_id,
                    "audio": payload,
                }))

        def __aiter__(self):
            return self

        async def __anext__(self):
            value = await self.messages.get()
            if value is None:
                raise StopAsyncIteration
            return value

        async def close(self):
            self.state = State.CLOSED
            await self.messages.put(None)

    socket = Socket()

    async def fake_connect(*args, **kwargs):
        return socket

    monkeypatch.setattr(fish_module, "websocket_connect", fake_connect)
    frames = _capture_frames(service)
    manager = await _start_service(service)
    try:
        await service.process_frame(
            TTSSpeakFrame(text="hello Fish Audio"), FrameDirection.DOWNSTREAM
        )
        audio_frame = await _wait_for_frame(frames, TTSAudioRawFrame)
        assert audio_frame.audio == payload
        assert any(item.get("event") == "text" and item.get("text") == "hello Fish Audio"
                   for item in socket.sent)
    finally:
        await _stop_service(service, manager)
        await socket.close()


@pytest.mark.asyncio
async def test_cartesia_tts_text_to_audio_with_fake_websocket(monkeypatch, google_credentials_json):
    import base64
    import json

    from pipecat.frames.frames import TTSAudioRawFrame, TTSSpeakFrame
    from pipecat.processors.frame_processor import FrameDirection
    from websockets.protocol import State
    import app.agent.providers.cartesia_service as cartesia_module

    service = build_tts_provider(
        "cartesia", configured_settings=_configured_settings(google_credentials_json)
    )
    payload = b"\x01\x00\x02\x00\x03\x00"

    class Socket:
        def __init__(self):
            self.state = State.OPEN
            self.sent = []
            self.messages = asyncio.Queue()

        async def send(self, value):
            self.sent.append(value)
            message = json.loads(value)
            text = message.get("transcript", message.get("text", ""))
            if text.strip() and message.get("context_id"):
                context_id = message["context_id"]
                await self.messages.put(json.dumps({
                    "type": "chunk",
                    "context_id": context_id,
                    "data": base64.b64encode(payload).decode("ascii"),
                }))
                await self.messages.put(json.dumps({
                    "type": "done", "context_id": context_id,
                }))

        def __aiter__(self):
            return self

        async def __anext__(self):
            value = await self.messages.get()
            if value is None:
                raise StopAsyncIteration
            return value

        async def close(self):
            self.state = State.CLOSED
            await self.messages.put(None)

    socket = Socket()

    async def fake_connect(*args, **kwargs):
        return socket

    monkeypatch.setattr(cartesia_module, "websocket_connect", fake_connect)
    frames = _capture_frames(service)
    manager = await _start_service(service)
    try:
        await service.process_frame(
            TTSSpeakFrame(text="hello Cartesia"), FrameDirection.DOWNSTREAM
        )
        audio_frame = await _wait_for_frame(frames, TTSAudioRawFrame)
        assert audio_frame.audio == payload
        assert any("hello Cartesia" in str(item) for item in socket.sent)
    finally:
        await _stop_service(service, manager)
        await socket.close()


@pytest.mark.asyncio
async def test_openai_tts_resamples_fixed_24khz_pcm(monkeypatch, google_credentials_json):
    _fake_openai_tts_network(monkeypatch, [b"\x00\x00" * 24])
    service = build_tts_provider("openai", configured_settings=_configured_settings(google_credentials_json))
    await service.start(StartFrame(audio_in_sample_rate=8000, audio_out_sample_rate=8000))
    frames = [frame async for frame in service.run_tts("hello")]
    audio = [frame for frame in frames if isinstance(frame, TTSAudioRawFrame)]
    assert len(audio) == 1
    assert audio[0].sample_rate == 8000
    assert len(audio[0].audio) == 16


@pytest.mark.asyncio
async def test_openai_tts_preserves_streaming_state_across_byte_chunks(monkeypatch, google_credentials_json):
    from app.agent.s2s.s2s_audio import resample_pcm16

    pcm = b"".join(struct.pack("<h", value) for value in range(24))
    chunks = [pcm[:1], pcm[1:7], pcm[7:8], pcm[8:19], pcm[19:]]
    _fake_openai_tts_network(monkeypatch, chunks)
    service = build_tts_provider("openai", configured_settings=_configured_settings(google_credentials_json))
    await service.start(StartFrame(audio_in_sample_rate=8000, audio_out_sample_rate=8000))
    frames = [frame async for frame in service.run_tts("hello")]
    audio = [frame for frame in frames if isinstance(frame, TTSAudioRawFrame)]
    assert b"".join(frame.audio for frame in audio) == resample_pcm16(
        pcm, source_rate=24000, target_rate=8000
    )
    assert all(frame.sample_rate == 8000 for frame in audio)
    assert any(isinstance(frame, TTSStoppedFrame) for frame in frames)


def test_streaming_pcm16_resampler_matches_batch_for_arbitrary_chunks():
    from app.agent.providers.pcm16_resampler import PCM16Resampler
    from app.agent.s2s.s2s_audio import resample_pcm16

    pcm = b"".join(struct.pack("<h", value) for value in range(-30, 30))
    for source_rate, target_rate in ((24000, 8000), (24000, 16000), (8000, 16000), (24000, 11025)):
        expected = resample_pcm16(pcm, source_rate=source_rate, target_rate=target_rate)
        for chunk_size in (1, 2, 3, 7, 32):
            converter = PCM16Resampler(source_rate=source_rate, target_rate=target_rate)
            actual = b"".join(
                converter.convert(pcm[offset : offset + chunk_size])
                for offset in range(0, len(pcm), chunk_size)
            ) + converter.finish()
            assert actual == expected, (source_rate, target_rate, chunk_size)


def _wav_with_metadata(pcm: bytes, sample_rate: int = 8000) -> bytes:
    fmt = struct.pack("<HHIIHH", 1, 1, sample_rate, sample_rate * 2, 2, 16)
    chunks = (
        b"fmt " + struct.pack("<I", len(fmt)) + fmt
        + b"LIST" + struct.pack("<I", 4) + b"INFO"
        + b"data" + struct.pack("<I", len(pcm)) + pcm
    )
    return b"RIFF" + struct.pack("<I", len(chunks) + 4) + b"WAVE" + chunks


@pytest.mark.asyncio
async def test_google_tts_removes_wav_container_and_preserves_pcm(monkeypatch, google_credentials_json):
    from app.agent.providers.google_tts_service import _pcm_from_google_audio

    pcm = b"\x01\x00\x02\x00\x03\x00\x04\x00"
    payload = _wav_with_metadata(pcm)
    assert _pcm_from_google_audio(payload, requested_rate=8000) == pcm

    from app.agent.s2s.s2s_audio import resample_pcm16

    source_pcm = b"".join(struct.pack("<h", value) for value in range(24))
    source_wav = _wav_with_metadata(source_pcm, sample_rate=24000)
    assert _pcm_from_google_audio(source_wav, requested_rate=8000) == resample_pcm16(
        source_pcm, source_rate=24000, target_rate=8000
    )

    service = build_tts_provider("google", configured_settings=_configured_settings(google_credentials_json))

    class Client:
        def __init__(self):
            self.request = None

        async def synthesize_speech(self, *, request):
            self.request = request
            return SimpleNamespace(audio_content=payload)

    client = Client()
    service._client = client
    await service.start(StartFrame(audio_in_sample_rate=8000, audio_out_sample_rate=8000))
    frames = [frame async for frame in service.run_tts("hello")]
    audio = [frame for frame in frames if isinstance(frame, TTSAudioRawFrame)]
    assert b"".join(frame.audio for frame in audio) == pcm
    assert client.request.audio_config.sample_rate_hertz == 8000


def test_tts_language_defaults_are_provider_specific(google_credentials_json):
    configured = _configured_settings(google_credentials_json)
    multilingual = build_tts_provider(
        "elevenlabs", language="multi", configured_settings=configured
    )
    assert multilingual.model_name == "eleven_multilingual_v2"

    spanish = build_tts_provider(
        "elevenlabs", language="es-MX", configured_settings=configured
    )
    assert spanish.model_name == "eleven_flash_v2_5"

    with pytest.raises(UnsupportedProviderFeatureError):
        build_tts_provider(
            "elevenlabs",
            model="eleven_turbo_v2_5",
            language="es-MX",
            configured_settings=configured,
        )
    with pytest.raises(UnsupportedProviderFeatureError):
        build_tts_provider("cartesia", language="multi", configured_settings=configured)


def test_assemblyai_current_and_legacy_wire_parameters(google_credentials_json):
    from urllib.parse import parse_qs, urlsplit

    configured = _configured_settings(google_credentials_json)
    current = build_stt_provider(
        "assemblyai", language="es-MX", configured_settings=configured
    )
    query = parse_qs(urlsplit(current._build_ws_url()).query)
    assert query["speech_model"] == ["assemblyai-stt-3-7-realtime-agent"]
    assert query["language_codes"] == ['["es"]']
    assert query["min_turn_silence"] == ["128"]
    assert query["max_turn_silence"] == ["1280"]
    assert "formatted_finals" not in query
    assert "end_of_turn_confidence_threshold" not in query

    multilingual = build_stt_provider(
        "assemblyai", language="multi", configured_settings=configured
    )
    multi_query = parse_qs(urlsplit(multilingual._build_ws_url()).query)
    assert "language_codes" not in multi_query

    legacy = build_stt_provider(
        "assemblyai",
        model="universal-streaming-multilingual",
        language="es-ES",
        configured_settings=configured,
    )
    legacy_query = parse_qs(urlsplit(legacy._build_ws_url()).query)
    assert legacy_query["speech_model"] == ["universal-streaming-multilingual"]
    assert legacy_query["formatted_finals"] == ["true"]
    assert legacy_query["max_turn_silence"] == ["250"]
    assert "language_codes" not in legacy_query

    with pytest.raises(UnsupportedProviderFeatureError, match="does not support"):
        build_stt_provider("assemblyai", language="bn-BD", configured_settings=configured)


@pytest.mark.asyncio
async def test_deepgram_tts_text_to_audio_with_fake_sdk(monkeypatch, google_credentials_json):
    service = build_tts_provider(
        "deepgram", configured_settings=_configured_settings(google_credentials_json)
    )
    calls = []
    payload = b"\x01\x00\x02\x00\x03\x00"

    class Response:
        async def aiter_bytes(self):
            yield payload[:3]
            yield payload[3:]

    class Endpoint:
        async def stream_raw(self, body, options):
            calls.append((body, options))
            return Response()

    class AsyncRest:
        def v(self, _version):
            return Endpoint()

    class Client:
        def __init__(self):
            self.speak = SimpleNamespace(asyncrest=AsyncRest())

    # Replace the Deepgram SDK client, not DeepgramTTSService.run_tts().
    service._deepgram_client = Client()
    await service.start(StartFrame(audio_in_sample_rate=8000, audio_out_sample_rate=8000))
    frames = [frame async for frame in service.run_tts("hello Deepgram")]
    audio = [frame for frame in frames if isinstance(frame, TTSAudioRawFrame)]
    assert b"".join(frame.audio for frame in audio) == payload
    assert calls[0][0] == {"text": "hello Deepgram"}
    assert calls[0][1].sample_rate == 8000


@pytest.mark.asyncio
async def test_minimax_http_request_contains_pipeline_rate(monkeypatch, google_credentials_json):
    service = build_tts_provider("minimax", configured_settings=_configured_settings(google_credentials_json))
    await service._session.close()

    class Content:
        def __init__(self, payload):
            self.payload = payload

        async def iter_chunked(self, _size):
            yield self.payload

    class Response:
        status = 200

        def __init__(self, payload):
            self.content = Content(payload)

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return None

    class Session:
        def __init__(self):
            self.request = None

        def post(self, url, *, headers, json):
            self.request = (url, headers, json)
            # Two blocks ensure the first audio block is parsed while the
            # parent retains the final block in its buffer.
            payload = (
                b'data: {"data":{"audio":"0102"}}\n\n'
                b'data: {"extra_info":{}}\n\n'
            )
            return Response(payload)

    session = Session()
    service._session = session
    service._owns_aiohttp_session = False
    await service.start(StartFrame(audio_in_sample_rate=8000, audio_out_sample_rate=8000))
    frames = [frame async for frame in service.run_tts("hello")]
    audio = [frame for frame in frames if isinstance(frame, TTSAudioRawFrame)]
    assert session.request[2]["audio_setting"]["sample_rate"] == 8000
    assert b"".join(frame.audio for frame in audio) == b"\x01\x02"
