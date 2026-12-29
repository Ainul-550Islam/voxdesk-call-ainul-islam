"""Offline P31 routing and round-trip contract tests.

No provider network is used.  These tests prove that catalog metadata and
validation happen before credentials or a provider client are touched.
"""
from __future__ import annotations

import base64
import io
import wave
from types import SimpleNamespace

import pytest

from app.agent.language import resolve_language_config
from app.agent.providers.stt_providers import build_stt_provider
from app.agent.providers.tts_providers import build_tts_provider
from app.services import language_catalog_service as catalog
from app.services.language_roundtrip_service import (
    compare_transcripts,
    pcm16_to_wav_base64,
    run_language_roundtrip,
)


def test_catalog_has_distinct_languages_and_honest_statuses() -> None:
    result = catalog.language_catalog(refresh=True)
    codes = [row["code"] for row in result["languages"]]
    assert result["distinct_language_count"] == len(codes) == len(set(codes))
    assert len(codes) >= 100
    assert result["count"] == len(codes)
    assert all(row["status"] in {"tested", "untested"} for row in result["languages"])
    assert all(row["tested"] == (row["status"] == "tested") for row in result["languages"])
    assert result["live_probe"] == "not_performed"
    # The catalog is a discovery view, not a claim that every row has a
    # complete STT/TTS route or configured credentials.
    assert result["routeable_count"] == sum(row["routeable"] for row in result["languages"])


def test_every_supported_route_has_a_builder_compatible_profile() -> None:
    from app.agent.providers.registry import resolve_provider_spec
    from app.agent.providers.speech_common import parse_language

    rows = catalog.language_catalog(refresh=True)["languages"]
    checked = 0
    for row in rows:
        if not row["supported"]:
            continue
        # This is a catalog/builder contract sweep, not permission to enable a
        # language without P32 safety copy.  Production resolution defaults to
        # require_safety=True and is tested separately below.
        profile = resolve_language_config(row["code"], require_safety=False)
        for category, provider, locale, model in (
            ("stt", profile.stt_provider, profile.stt_language, profile.stt_model),
            ("tts", profile.tts_provider, profile.tts_language, profile.tts_model),
        ):
            catalog.require_provider_language(category, provider, locale)
            parse_language(locale, provider=provider)
            assert model in resolve_provider_spec(category, provider).models, (
                row["code"], category, provider, model
            )
        checked += 1
    assert checked == sum(row["supported"] for row in rows)


def test_profile_prefers_configured_candidates_when_available(monkeypatch) -> None:
    resolve_language_config.cache_clear()
    azure_stt = {
        "provider": "azure",
        "locale": "en-US",
        "default_model": "default",
    }
    azure_tts = {
        "provider": "azure",
        "locale": "en-US",
        "default_model": "en-US-SaraNeural",
    }
    monkeypatch.setattr(
        catalog,
        "route_for_language",
        lambda *args, **kwargs: {
            "stt": [{"provider": "deepgram"}, azure_stt],
            "tts": [{"provider": "elevenlabs"}, azure_tts],
            "available_stt": [azure_stt],
            "available_tts": [azure_tts],
        },
    )
    try:
        profile = resolve_language_config("en-US")
        assert profile.stt_provider == "azure"
        assert profile.tts_provider == "azure"
        assert profile.stt_model == "default"
        assert profile.tts_model == "en-US-SaraNeural"
    finally:
        resolve_language_config.cache_clear()


def test_unknown_language_is_refused_before_provider_configuration() -> None:
    for code in ("xx-YY", "klingon", "es-XX"):
        with pytest.raises(catalog.LanguageRoutingError):
            catalog.canonical_language_code(code)
        with pytest.raises(catalog.LanguageRoutingError):
            catalog.route_for_language(code)

    # The builders must reject the code before asking for an API key.  An
    # empty settings object would otherwise raise ProviderNotConfigured.
    with pytest.raises(catalog.LanguageRoutingError):
        build_stt_provider("deepgram", language="xx-YY", configured_settings=SimpleNamespace())
    with pytest.raises(catalog.LanguageRoutingError):
        build_tts_provider("elevenlabs", language="xx-YY", configured_settings=SimpleNamespace())


def test_runtime_profile_refuses_language_without_safety_copy() -> None:
    from app.core.safety_phrases import LanguageNotReadyError

    with pytest.raises(LanguageNotReadyError):
        resolve_language_config("iu")
    # The explicit catalog-inspection mode remains available for P31 metadata,
    # but cannot be mistaken for a live runtime enablement decision.
    profile = resolve_language_config("iu", require_safety=False)
    assert profile.stt_provider and profile.tts_provider


def test_language_policy_rejects_unready_languages() -> None:
    from app.agent.language import LanguagePolicy, build_language_policy

    with pytest.raises(ValueError, match="safety phrases"):
        build_language_policy(languages=["en-US", "iu"], language="en-US")
    policy = LanguagePolicy(primary="en-US", allowlist=("en-US", "iu"))
    assert not policy.allows("iu")


def test_route_contains_only_provider_catalog_entries() -> None:
    route = catalog.route_for_language("af")
    assert route["supported"] is True
    assert route["stt"] and route["tts"]
    for item in [*route["stt"], *route["tts"]]:
        # Re-resolving through the provider's own map proves that the selected
        # provider code came from that map, rather than a hand-written alias.
        selected = catalog.require_provider_language(
            item["category"], item["provider"], item["locale"]
        )
        assert selected.provider == item["provider"]
        assert selected.language == "af"


def test_language_without_complete_stt_and_tts_route_is_refused() -> None:
    rows = catalog.language_catalog()["languages"]
    incomplete = next(row for row in rows if not row["supported"])
    with pytest.raises(catalog.LanguageRoutingError):
        catalog.route_for_language(incomplete["code"])
    with pytest.raises(ValueError):
        resolve_language_config(incomplete["code"])


def test_regional_request_uses_base_language_but_preserves_requested_locale() -> None:
    route = catalog.route_for_language("es-MX")
    assert route["language"] == "es"
    assert route["requested_code"] == "es-MX"
    profile = resolve_language_config("es-MX")
    assert profile.code == "es-MX"
    assert profile.stt_language
    assert profile.tts_language


def test_tested_status_means_attempted_not_passed() -> None:
    catalog.clear_roundtrip_results()
    try:
        catalog.record_roundtrip_result("en", {"passed": False, "error": "no audio"})
        row = catalog.get_language_status("en-US")
        assert row["tested"] is True
        assert row["status"] == "tested"
        assert row["roundtrip_passed"] is False
    finally:
        catalog.clear_roundtrip_results()
    assert catalog.get_language_status("en-US")["status"] == "untested"


def test_playht_remains_non_selectable_in_language_provider_status() -> None:
    providers = {
        (row["category"], row["provider"]): row
        for row in catalog.language_catalog()["providers"]
    }
    playht = providers[("tts", "playht")]
    assert playht["implemented"] is False
    assert playht["selectable"] is False


def test_transcript_comparison_and_wav_sample() -> None:
    compared = compare_transcripts("Hello, world!", "hello world")
    assert compared["passed"] is True
    assert compared["similarity"] == 1.0
    assert compare_transcripts("Hello", "completely different")["passed"] is False

    encoded = pcm16_to_wav_base64(b"\x01\x00\x02\x00", 8000)
    raw = base64.b64decode(encoded)
    with wave.open(io.BytesIO(raw), "rb") as handle:
        assert handle.getframerate() == 8000
        assert handle.getnchannels() == 1
        assert handle.getsampwidth() == 2
        assert handle.readframes(2) == b"\x01\x00\x02\x00"


@pytest.mark.asyncio
async def test_runtime_resolver_uses_catalog_route_for_legacy_defaults(db) -> None:
    from uuid import uuid4

    from app.db.models import Tenant
    from app.runtime.agent_config_resolver import resolve_runtime_config

    tenant = Tenant(
        id=uuid4(), name="Legacy Bengali route", language="bn-BD", twilio_number="+15550001001"
    )
    db.add(tenant)
    await db.flush()

    cfg = await resolve_runtime_config(db, tenant=tenant)
    profile = resolve_language_config("bn-BD")
    assert cfg.stt_provider == profile.stt_provider
    assert cfg.stt_model == profile.stt_model
    assert cfg.stt_language == profile.stt_language
    assert cfg.tts_provider == profile.tts_provider
    assert cfg.tts_model == profile.tts_model
    assert cfg.tts_language == profile.tts_language
    # This route is deliberately not the legacy ElevenLabs default.
    assert cfg.tts_provider == "cartesia"


@pytest.mark.asyncio
async def test_runtime_resolver_preserves_explicit_agent_provider_and_model(db) -> None:
    from uuid import uuid4

    from app.db.models import Agent, Tenant
    from app.runtime.agent_config_resolver import resolve_runtime_config

    tenant = Tenant(
        id=uuid4(), name="Explicit speech route", language="bn-BD", twilio_number="+15550001002"
    )
    db.add(tenant)
    await db.flush()
    agent = Agent(
        id=uuid4(),
        tenant_id=tenant.id,
        external_key="explicit-speech-route",
        name="Explicit speech route",
        status="published",
        current_draft_config={
            "stt": {
                "provider": "assemblyai",
                "model": "universal-streaming-multilingual",
            },
            "voice": {
                "provider": "google",
                "model": "en-US-Neural2-F",
            },
        },
    )
    db.add(agent)
    await db.flush()

    cfg = await resolve_runtime_config(db, tenant=tenant, agent_id=agent.id)
    assert cfg.stt_provider == "assemblyai"
    assert cfg.stt_model == "universal-streaming-multilingual"
    assert cfg.tts_provider == "google"
    assert cfg.tts_model == "en-US-Neural2-F"
    # The explicit providers did not invent a provider-specific language code.
    assert cfg.stt_language == "bn-BD"
    assert cfg.tts_language == "bn-BD"


@pytest.mark.asyncio
async def test_runtime_resolver_keeps_multilingual_detection_mode(db) -> None:
    from uuid import uuid4

    from app.db.models import Agent, Tenant
    from app.runtime.agent_config_resolver import resolve_runtime_config

    tenant = Tenant(
        id=uuid4(), name="Multilingual route", language="en-US", twilio_number="+15550001003"
    )
    db.add(tenant)
    await db.flush()
    agent = Agent(
        id=uuid4(),
        tenant_id=tenant.id,
        external_key="multilingual-route",
        name="Multilingual route",
        status="published",
        current_draft_config={
            "language": {"primary": "en-US", "auto_detect": True},
            "voice_behavior": {"languages": ["multi", "en-US", "bn-BD"]},
        },
    )
    db.add(agent)
    await db.flush()

    cfg = await resolve_runtime_config(db, tenant=tenant, agent_id=agent.id)
    assert cfg.auto_detect_language is True
    assert cfg.stt_provider == "deepgram"
    assert cfg.stt_language == "multi"
    assert cfg.tts_provider == "elevenlabs"
    assert cfg.tts_language == "multi"


@pytest.mark.asyncio
async def test_runtime_resolver_refuses_unknown_language_before_provider(db) -> None:
    from uuid import uuid4

    from app.db.models import Tenant
    from app.runtime.agent_config_resolver import resolve_runtime_config
    from app.services.language_catalog_service import LanguageRoutingError

    tenant = Tenant(
        id=uuid4(), name="Unknown language", language="xx-YY", twilio_number="+15550001004"
    )
    db.add(tenant)
    await db.flush()
    with pytest.raises(LanguageRoutingError):
        await resolve_runtime_config(db, tenant=tenant)


@pytest.mark.asyncio
async def test_roundtrip_runner_uses_real_services_with_fake_network(monkeypatch) -> None:
    """Drive real OpenAI services while replacing only their SDK network calls."""
    from app.services.language_roundtrip_service import (
        PipecatRoundtripRunner,
        run_language_roundtrip,
    )

    pcm = b"\x01\x00\x02\x00" * 24
    calls = {"tts": [], "stt": []}

    class SpeechResponse:
        status_code = 200

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return None

        async def iter_bytes(self, _chunk_size):
            # Deliberately split the PCM stream at non-sample boundaries.
            yield pcm[:3]
            yield pcm[3:17]
            yield pcm[19:]

        async def text(self):
            return ""

    class SpeechResource:
        def __init__(self):
            self.with_streaming_response = self

        def create(self, **kwargs):
            calls["tts"].append(kwargs)
            return SpeechResponse()

    class TranscriptionsResource:
        async def create(self, **kwargs):
            calls["stt"].append(kwargs)
            # The segmented Whisper service must receive WAV through the real
            # UserStartedSpeakingFrame -> AudioRawFrame -> UserStoppedSpeakingFrame path.
            assert kwargs["file"][1].startswith(b"RIFF")
            return SimpleNamespace(text="Hello world")

    class AudioResource:
        def __init__(self):
            self.speech = SpeechResource()
            self.transcriptions = TranscriptionsResource()

    class FakeOpenAIClient:
        def __init__(self, **kwargs):
            self.audio = AudioResource()

    import pipecat.services.openai.tts as openai_tts_module
    import pipecat.services.whisper.base_stt as whisper_base_module

    def fake_client(**kwargs):
        return FakeOpenAIClient(**kwargs)

    monkeypatch.setattr(openai_tts_module, "AsyncOpenAI", fake_client)
    monkeypatch.setattr(whisper_base_module, "AsyncOpenAI", fake_client)

    runner = PipecatRoundtripRunner(
        language="en-US",
        tts_provider="openai",
        stt_provider="openai_whisper",
        voice_id="alloy",
        tts_model="gpt-4o-mini-tts",
        stt_model="gpt-4o-transcribe",
        tts_language="en-US",
        # A different STT locale verifies that each side keeps its own route.
        stt_language="es",
        sample_rate=8000,
        configured_settings=SimpleNamespace(openai_api_key="sk-test"),
    )
    catalog.clear_roundtrip_results()
    try:
        result = await run_language_roundtrip(
            "en-US", "Hello world", runner=runner
        )
    finally:
        catalog.clear_roundtrip_results()

    assert result["passed"] is True
    assert result["transcribed"] == "Hello world"
    assert result["live_provider_call"] is True
    assert result["tested"] is True
    assert result["status"] == "tested"
    assert result["real_world_accuracy_verified"] is False
    assert result["audio_wav_base64"]
    assert calls["tts"][0]["input"] == "Hello world"
    assert calls["tts"][0]["model"] == "gpt-4o-mini-tts"
    assert calls["stt"][0]["model"] == "gpt-4o-transcribe"
    assert calls["stt"][0]["language"] == "es"


@pytest.mark.asyncio
async def test_language_catalog_api_is_reachable(client, viewer_a) -> None:
    from tests.conftest import auth_headers

    response = await client.get(
        "/api/agents/languages",
        headers=await auth_headers(client, viewer_a),
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["distinct_language_count"] == len(body["languages"]) >= 100
    assert all(row["status"] in {"tested", "untested"} for row in body["languages"])
    assert body["live_probe"] == "not_performed"


@pytest.mark.asyncio
async def test_language_enable_api_refuses_missing_safety_before_write(client, owner_a) -> None:
    from tests.conftest import auth_headers

    response = await client.post(
        "/api/agents/languages/ast/enable",
        headers=await auth_headers(client, owner_a),
    )
    assert response.status_code == 409, response.text
    assert response.json()["detail"]["code"] == "language_route_unavailable"
    assert "safety phrases" in response.json()["detail"]["message"]
