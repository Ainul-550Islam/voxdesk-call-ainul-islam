"""PART 12 / P12-08 and P30 — Soniox configuration, auth, endpointing presets, medical vocabulary.

The builder returns `VoxSonioxSTTService`, a subclass of Pipecat's `SonioxSTTService` that sends the
key as `Authorization: Bearer <key>` and leaves `api_key` out of the start message. The wire test at
the bottom of this module runs that subclass against a real local WebSocket server and reads the
handshake header and the first frame. Audio in gives a transcript out in `test_providers_are_real.py`.
"""

from __future__ import annotations

import asyncio
import json

import pytest
from pipecat.frames.frames import EndFrame
from pipecat.pipeline.pipeline import Pipeline
from pipecat.pipeline.runner import PipelineRunner
from pipecat.pipeline.task import PipelineTask
from pipecat.services.soniox.stt import SonioxInputParams, SonioxSTTService
from websockets.asyncio.server import serve

from app.agent.providers import ProviderNotConfigured, build_stt_provider
from app.agent.providers.soniox_stt import (
    VoxSonioxSTTService,
    soniox_auth_headers,
    soniox_start_message,
)
from app.agent.providers.stt_providers import (
    ENDPOINTING_PRESETS,
    MEDICAL_VOCABULARY_EN,
    endpointing_ms,
    medical_vocabulary,
    soniox_endpointing_preset,
)


class _Settings:
    soniox_api_key = "sx-test-key"


class _Cfg:
    stt_provider = "soniox"
    stt_model = None
    stt_language = "en-US"
    stt_endpointing_mode = None
    stt_medical_vocabulary = False
    stt_medical_terms = None
    boosted_keywords = None
    allowed_languages = ("en-US", "es-ES", "multi")


def test_builder_configures_the_current_soniox_model_and_pcm_at_8khz() -> None:
    svc = build_stt_provider("soniox", configured_settings=_Settings(), sample_rate=8000)
    assert isinstance(svc, SonioxSTTService)
    assert svc._params.model == "stt-rt-v6"
    assert svc._params.audio_format == "pcm_s16le"
    assert svc._params.num_channels == 1
    # The 8 kHz rate is sent on the wire at start; test_providers_are_real.py checks it there.


def test_language_hints_come_from_allowed_languages_without_the_auto_marker() -> None:
    svc = build_stt_provider("soniox", configured_settings=_Settings(), cfg=_Cfg())
    hints = {str(h.value) for h in svc._params.language_hints}
    assert hints == {"en-US", "es-ES"}


def test_medical_terms_go_to_context_terms_when_enabled() -> None:
    svc = build_stt_provider(
        "soniox",
        configured_settings=_Settings(),
        medical=True,
        language="en-US",
    )
    assert svc._params.context is not None
    assert set(MEDICAL_VOCABULARY_EN) <= set(svc._params.context.terms)


def test_the_builder_returns_the_header_auth_subclass() -> None:
    svc = build_stt_provider("soniox", configured_settings=_Settings(), sample_rate=8000)
    assert isinstance(svc, VoxSonioxSTTService)
    assert svc._api_key == "sx-test-key"


def test_the_default_endpointing_preset_is_sent_to_the_service() -> None:
    svc = build_stt_provider("soniox", configured_settings=_Settings(), sample_rate=8000)
    msg = svc.start_message()
    assert msg["endpoint_sensitivity"] == 0.7
    assert msg["max_endpoint_delay_ms"] == 1000


@pytest.mark.parametrize("mode", ["accuracy", "latency"])
def test_a_non_default_endpointing_mode_reaches_the_start_message(mode) -> None:
    svc = build_stt_provider(
        "soniox", configured_settings=_Settings(), endpointing_mode=mode, sample_rate=8000
    )
    expected = soniox_endpointing_preset(mode)
    msg = svc.start_message()
    assert msg["endpoint_sensitivity"] == expected["endpoint_sensitivity"]
    assert msg["max_endpoint_delay_ms"] == expected["max_endpoint_delay_ms"]


def test_an_unknown_endpointing_name_is_refused_for_soniox_too() -> None:
    with pytest.raises(ValueError, match="unknown stt_endpointing_mode"):
        build_stt_provider("soniox", configured_settings=_Settings(), endpointing_mode="turbo")


def test_the_retired_stt_rt_v3_model_is_not_accepted() -> None:
    with pytest.raises(ProviderNotConfigured, match="does not offer model 'stt-rt-v3'"):
        build_stt_provider("soniox", model="stt-rt-v3", configured_settings=_Settings())


def test_a_missing_soniox_key_is_refused_before_construction() -> None:
    class _Empty:
        pass

    with pytest.raises(ProviderNotConfigured):
        build_stt_provider("soniox", configured_settings=_Empty())


def test_medical_vocabulary_is_english_only_and_opt_in() -> None:
    assert medical_vocabulary(False) == []
    assert medical_vocabulary(True, language="es-US") == []
    terms = medical_vocabulary(True, language="en-GB")
    assert terms == list(MEDICAL_VOCABULARY_EN)


def test_medical_vocabulary_accepts_extra_terms_without_duplicates() -> None:
    terms = medical_vocabulary(True, extra_terms=["metformin", "  ", "ozempic"])
    assert terms.count("metformin") == 1
    assert "ozempic" in terms
    assert all(term == term.strip() for term in terms)


def test_endpointing_presets_are_ordered_and_explicit() -> None:
    assert (
        ENDPOINTING_PRESETS["latency"]
        < ENDPOINTING_PRESETS["default"]
        < ENDPOINTING_PRESETS["accuracy"]
    )
    assert endpointing_ms(None) == ENDPOINTING_PRESETS["default"]
    assert endpointing_ms("ACCURACY") == ENDPOINTING_PRESETS["accuracy"]


def test_an_unknown_endpointing_mode_fails_instead_of_guessing() -> None:
    with pytest.raises(ValueError, match="unknown stt_endpointing_mode"):
        endpointing_ms("turbo")


def test_soniox_endpointing_preset_uses_the_shared_mode_names() -> None:
    default = soniox_endpointing_preset(None)
    accuracy = soniox_endpointing_preset("ACCURACY")
    latency = soniox_endpointing_preset("latency")
    assert default == {"endpoint_sensitivity": 0.7, "max_endpoint_delay_ms": 1000}
    assert accuracy["max_endpoint_delay_ms"] > default["max_endpoint_delay_ms"]
    assert latency["max_endpoint_delay_ms"] < default["max_endpoint_delay_ms"]
    with pytest.raises(ValueError, match="unknown stt_endpointing_mode"):
        soniox_endpointing_preset("turbo")


# ---------------------------------------------------------------------------
# Header auth: the key goes in the upgrade request, never in the start message.
# ---------------------------------------------------------------------------


def test_the_auth_header_is_a_bearer_token() -> None:
    assert soniox_auth_headers("  sx-live-key ") == {"Authorization": "Bearer sx-live-key"}


def test_an_empty_key_cannot_build_an_auth_header() -> None:
    with pytest.raises(ValueError, match="empty"):
        soniox_auth_headers("   ")


def test_the_start_message_never_carries_the_key() -> None:
    msg = soniox_start_message(
        model="stt-rt-v6",
        audio_format="pcm_s16le",
        num_channels=1,
        sample_rate=8000,
        enable_endpoint_detection=True,
        language_hints=None,
        context=None,
        enable_speaker_diarization=False,
        enable_language_identification=False,
        client_reference_id=None,
        endpoint_sensitivity=0.7,
        max_endpoint_delay_ms=1000,
    )
    assert "api_key" not in msg
    assert msg["model"] == "stt-rt-v6"
    assert msg["audio_format"] == "pcm_s16le"
    assert msg["sample_rate"] == 8000
    assert msg["num_channels"] == 1


def test_endpoint_presets_are_left_out_when_endpoint_detection_is_off() -> None:
    svc = VoxSonioxSTTService(
        api_key="sx-test-key",
        endpoint_sensitivity=0.7,
        max_endpoint_delay_ms=1000,
        sample_rate=8000,
        params=SonioxInputParams(model="stt-rt-v6", audio_format="pcm_s16le", num_channels=1),
        vad_force_turn_endpoint=True,
    )
    msg = svc.start_message()
    assert msg["enable_endpoint_detection"] is False
    assert "endpoint_sensitivity" not in msg
    assert "max_endpoint_delay_ms" not in msg


@pytest.mark.timeout(60)
async def test_the_key_travels_in_the_upgrade_header_and_not_in_the_start_message() -> None:
    """A real local WebSocket server reads what the service sends. Only the endpoint is local."""
    seen: dict = {"messages": []}

    async def handler(ws) -> None:
        seen["auth"] = ws.request.headers.get("Authorization")
        async for message in ws:
            seen["messages"].append(message)
            if message == "":  # the stop-recording message; closing here ends the session
                break

    async with serve(handler, "127.0.0.1", 0) as server:
        port = server.sockets[0].getsockname()[1]
        svc = VoxSonioxSTTService(
            api_key="sx-wire-key",
            endpoint_sensitivity=0.7,
            max_endpoint_delay_ms=1000,
            url=f"ws://127.0.0.1:{port}/transcribe-websocket",
            sample_rate=8000,
            params=SonioxInputParams(model="stt-rt-v6", audio_format="pcm_s16le", num_channels=1),
        )
        sink_task = PipelineTask(Pipeline([svc]), cancel_on_idle_timeout=False)
        feed = asyncio.create_task(_end_pipeline_after_start(sink_task))
        await asyncio.wait_for(PipelineRunner().run(sink_task), timeout=20)
        await feed

    assert seen["auth"] == "Bearer sx-wire-key"
    start = json.loads(seen["messages"][0])
    assert "api_key" not in start
    assert "sx-wire-key" not in seen["messages"][0]
    assert start["model"] == "stt-rt-v6"
    assert start["audio_format"] == "pcm_s16le"
    assert start["sample_rate"] == 8000
    assert start["num_channels"] == 1
    assert start["endpoint_sensitivity"] == 0.7
    assert start["max_endpoint_delay_ms"] == 1000


async def _end_pipeline_after_start(task: PipelineTask) -> None:
    await asyncio.sleep(0.5)
    await task.queue_frame(EndFrame())
