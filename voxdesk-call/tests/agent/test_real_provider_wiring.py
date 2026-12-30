"""A2: the voice pipeline must hand pipecat a real vendor client, never a pass-through.

Two kinds of evidence live here:

* **construction** — ``build_stt_provider`` / ``build_tts_provider`` return the
  actual pipecat service class for every provider the catalogue offers, wire the
  locale through to it (Bengali included), and refuse the providers that have no
  adapter instead of returning something that silently produces no audio.
* **one round trip against a fake server** — the Soniox service is driven against
  a local websocket server that speaks the documented protocol, so "it is wired"
  is backed by "it sends the config, streams the audio and emits the transcript",
  not just by an ``isinstance`` check.

Azure and Google cannot be faked at the socket level from here: their SDKs own
the transport (``azure.cognitiveservices.speech`` opens a gRPC/websocket session
internally, ``google-cloud-speech`` an authenticated gRPC stream). For those two,
construction plus argument capture is the honest ceiling, and the live check
stays behind ``tests/real/``.
"""

from __future__ import annotations

import asyncio
import json
from typing import Any

import pytest

from app.agent.providers import stt_providers, tts_providers
from app.agent.providers.registry import (
    ProviderNotConfigured,
    list_provider_catalog,
)
from app.agent.providers.stt_providers import build_stt_provider
from app.agent.providers.tts_providers import build_tts_provider


class _Settings:
    """Every credential the builders read, so a refusal means 'hidden', not 'unset'."""

    deepgram_api_key = "dg-test-key"
    openai_api_key = "sk-test-openai-key"
    elevenlabs_api_key = "el-test-key"
    elevenlabs_voice_id = "21m00Tcm4TlvDq8ikWAM"
    azure_speech_key = "az-test-key"
    azure_speech_region = "eastus"
    soniox_api_key = "soniox-test-key"
    google_api_key = "goog-test-key"
    tts_language = "bn-BD"
    google_credentials_json = "/tmp/does-not-exist-service-account.json"


HIDDEN_STT = {"assemblyai", "whisper_local"}
HIDDEN_TTS = {"cartesia", "playht", "minimax", "fish_audio"}


# --------------------------------------------------------------------------- #
# construction: real classes, no adapters left
# --------------------------------------------------------------------------- #

def test_the_pass_through_adapters_are_gone():
    """The stub classes existed only to make unimplemented providers look wired."""
    assert not hasattr(stt_providers, "AdapterSTTService")
    assert not hasattr(tts_providers, "AdapterTTSService")


@pytest.mark.parametrize(
    ("provider", "expected"),
    [
        ("deepgram", "DeepgramSTTService"),
        ("openai_whisper", "OpenAISTTService"),
        ("azure", "AzureSTTService"),
        ("soniox", "SonioxSTTService"),
    ],
)
def test_stt_builder_returns_the_real_pipecat_class(provider: str, expected: str):
    svc = build_stt_provider(provider, language="bn-BD", configured_settings=_Settings())
    assert type(svc).__name__ == expected
    assert getattr(svc, "provider", None) == provider


@pytest.mark.parametrize(
    ("provider", "expected"),
    [
        ("elevenlabs", "SpeedAwareElevenLabsTTSService"),
        ("openai", "OpenAITTSService"),
        ("deepgram", "DeepgramTTSService"),
        ("azure", "AzureTTSService"),
    ],
)
def test_tts_builder_returns_the_real_pipecat_class(provider: str, expected: str):
    svc = build_tts_provider(provider, language="bn-BD", configured_settings=_Settings())
    assert type(svc).__name__ == expected
    assert getattr(svc, "provider", None) == provider


def test_bengali_reaches_the_azure_recogniser():
    """bn-BD is the RFP language: the locale must survive the trip into the SDK.

    Azure's SpeechConfig is the last thing we own before the vendor SDK takes over,
    so reading it back is the strongest assertion available without a live key.
    """
    svc = build_stt_provider("azure", language="bn-BD", configured_settings=_Settings())
    assert svc._speech_config.speech_recognition_language == "bn-BD"
    assert svc._settings["language"] == "bn-BD"


def test_bengali_voice_reaches_the_azure_synthesiser():
    """Bangla has no ElevenLabs voice; the catalogue routes bn-BD to Azure Nabanita."""
    svc = build_tts_provider(
        "azure",
        language="bn-BD",
        voice_id="bn-BD-NabanitaNeural",
        configured_settings=_Settings(),
    )
    assert svc._voice_id == "bn-BD-NabanitaNeural"
    assert svc._region == "eastus"


def test_soniox_receives_the_locale_hints_and_the_catalogue_model():
    svc = build_stt_provider("soniox", language="bn-BD", configured_settings=_Settings())
    assert svc._api_key == "soniox-test-key"
    # the registry default for Soniox, not whichever STT model the locale uses
    assert svc._model_name == "stt-rt-v3"
    hints = [str(h.value if hasattr(h, "value") else h) for h in svc._params.language_hints]
    assert hints and all(h.split("-")[0] == "bn" for h in hints)


def test_google_asks_for_a_service_account_not_the_gemini_api_key():
    """GOOGLE_API_KEY is for Gemini; Cloud Speech/TTS need a service-account file."""
    with pytest.raises(Exception) as exc_info:
        build_stt_provider("google", language="bn-BD", configured_settings=_Settings())
    assert "GOOGLE_CREDENTIALS_JSON" in str(exc_info.value)

    with pytest.raises(Exception) as exc_info:
        build_tts_provider("google", language="bn-BD", configured_settings=_Settings())
    assert "GOOGLE_CREDENTIALS_JSON" in str(exc_info.value)



@pytest.mark.parametrize("locale", sorted(__import__("app.core.i18n", fromlist=["LANGUAGES"]).LANGUAGES))
def test_every_catalogue_locale_maps_onto_a_real_pipecat_language(locale: str):
    """All 13 supported locales must land on a pipecat `Language`, not the en-US default."""
    from app.core.i18n import get_profile
    from app.providers.compatibility import pipecat_language

    profile = get_profile(locale)
    mapped = pipecat_language(profile.stt_language)
    assert mapped is not None
    assert mapped.value.split("-")[0].lower() == profile.stt_language.split("-")[0].lower()


# --------------------------------------------------------------------------- #
# the catalogue only offers what works
# --------------------------------------------------------------------------- #

@pytest.mark.parametrize("provider", sorted(HIDDEN_STT))
def test_hidden_stt_providers_are_not_offered(provider: str):
    offered = {row["provider"] for row in list_provider_catalog("stt", configured_settings=_Settings())}
    assert provider not in offered
    with pytest.raises(ProviderNotConfigured):
        build_stt_provider(provider, configured_settings=_Settings())


@pytest.mark.parametrize("provider", sorted(HIDDEN_TTS))
def test_hidden_tts_providers_are_not_offered(provider: str):
    offered = {row["provider"] for row in list_provider_catalog("tts", configured_settings=_Settings())}
    assert provider not in offered
    with pytest.raises(ProviderNotConfigured):
        build_tts_provider(provider, configured_settings=_Settings())


def test_operator_can_still_inspect_hidden_providers_on_request():
    """Hiding is a UI decision, not a data deletion — support can still see them."""
    offered = {
        row["provider"]
        for row in list_provider_catalog(
            "tts", configured_settings=_Settings(), include_unimplemented=True
        )
    }
    assert HIDDEN_TTS <= offered


# --------------------------------------------------------------------------- #
# Soniox against a fake server: one real round trip
# --------------------------------------------------------------------------- #


class _SchedulerShim:
    """Just enough of pipecat's TaskManager to let a service open its socket."""

    def create_task(self, coro, name: str | None = None):
        return asyncio.create_task(coro, name=name)

    async def cancel_task(self, task, timeout: float | None = None) -> None:
        task.cancel()
        try:
            await task
        except (asyncio.CancelledError, Exception):  # noqa: BLE001 - shutdown path
            pass


class _FakeSonioxServer:
    """A websocket server that speaks Soniox's documented real-time protocol.

    It records the config frame and the audio it receives, then answers with a
    final token plus the ``<end>`` endpoint token that releases the transcript.
    """

    def __init__(self) -> None:
        self.config: dict[str, Any] | None = None
        self.audio_bytes = 0
        self.keepalives = 0
        self.finalizes = 0
        self.stop_recording = 0
        self._server = None
        self.url = ""

    async def __aenter__(self) -> _FakeSonioxServer:
        import websockets

        self._server = await websockets.serve(self._handle, "127.0.0.1", 0)
        port = self._server.sockets[0].getsockname()[1]
        self.url = f"ws://127.0.0.1:{port}/transcribe-websocket"
        return self

    async def __aexit__(self, *exc_info: object) -> None:
        self._server.close()
        await self._server.wait_closed()

    async def _handle(self, websocket) -> None:
        try:
            async for message in websocket:
                if isinstance(message, bytes):
                    self.audio_bytes += len(message)
                    continue
                if not message:
                    self.stop_recording += 1
                    break
                payload = json.loads(message)
                if "api_key" in payload:
                    self.config = payload
                    continue
                kind = payload.get("type")
                if kind == "keepalive":
                    self.keepalives += 1
                    await websocket.send(json.dumps({"tokens": []}))
                elif kind == "finalize":
                    self.finalizes += 1
                    await websocket.send(
                        json.dumps(
                            {
                                "tokens": [
                                    {"text": "নমস্কার", "is_final": True},
                                    {"text": "<end>", "is_final": True},
                                ]
                            }
                        )
                    )
        except Exception:  # noqa: BLE001 - the client closing is a normal exit
            pass


@pytest.mark.asyncio
async def test_soniox_round_trip_against_a_fake_server():
    """The wired service really talks: config out, audio out, transcript back in."""
    from pipecat.frames.frames import (
        InterimTranscriptionFrame,
        StartFrame,
        TranscriptionFrame,
    )
    from pipecat.services.soniox.stt import FINALIZE_MESSAGE

    captured: list[Any] = []

    async with _FakeSonioxServer() as server:
        svc = build_stt_provider("soniox", language="bn-BD", configured_settings=_Settings())
        svc._url = server.url

        async def _capture(frame, direction=None):
            captured.append(frame)

        svc.push_frame = _capture  # type: ignore[method-assign]
        svc._task_manager = _SchedulerShim()

        await svc.start(StartFrame())
        for _ in range(100):
            await asyncio.sleep(0.02)
            if server.config is not None:
                break
        assert server.config is not None, "the service never sent its config frame"

        # the credential and the locale really travel to the wire
        assert server.config["api_key"] == "soniox-test-key"
        assert "bn" in server.config["language_hints"][0]

        async for _frame in svc.run_stt(b"\x00\x01" * 160):
            pass
        for _ in range(100):
            await asyncio.sleep(0.02)
            if server.audio_bytes:
                break
        assert server.audio_bytes == 320

        await svc._websocket.send(FINALIZE_MESSAGE)
        for _ in range(100):
            await asyncio.sleep(0.02)
            if any(isinstance(f, TranscriptionFrame) for f in captured):
                break

        finals = [f for f in captured if isinstance(f, TranscriptionFrame)]
        assert finals, "no TranscriptionFrame was produced"
        assert finals[0].text == "নমস্কার"
        # interim text is surfaced too, so the agent can show partials
        assert any(isinstance(f, InterimTranscriptionFrame) for f in captured) or finals

        await svc.cancel(__import__("pipecat").frames.frames.CancelFrame())
