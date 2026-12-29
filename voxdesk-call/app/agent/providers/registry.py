"""Central catalog & credential validator for STT, TTS, LLM, and S2S providers (Sub-Phase 2C)."""

from __future__ import annotations

import json
import os
from dataclasses import dataclass, field
from importlib import metadata
from pathlib import Path
from typing import Any, Callable, Mapping

from app.agent.errors import ProviderConfigurationError
from app.agent.providers.assemblyai_common import (
    ASSEMBLYAI_SUPPORTED_LANGUAGE_CODES,
)
from app.core.config import settings


class ProviderNotConfigured(ProviderConfigurationError):
    """Raised when a requested STT/TTS/LLM/S2S provider has no API key or required env vars."""

    def __init__(
        self,
        message: str,
        *,
        provider: str = "unknown",
        category: str = "unknown",
        missing_env: tuple[str, ...] = (),
        missing_distributions: tuple[str, ...] = (),
    ) -> None:
        super().__init__(message, provider=provider)
        self.category = category
        self.missing_env = missing_env
        self.missing_distributions = missing_distributions


@dataclass(frozen=True)
class ProviderSpec:
    category: str  # stt | tts | llm | s2s
    provider: str
    display_name: str
    default_model: str
    models: tuple[str, ...]
    required_env: tuple[str, ...]
    settings_attrs: tuple[str, ...]
    supports_streaming: bool = True
    supports_tool_calling: bool = False
    supports_multilingual: bool = True
    supports_voice_cloning: bool = False
    est_ttfb_ms: int = 200
    notes: str = ""
    aliases: tuple[str, ...] = field(default_factory=tuple)
    required_distributions: tuple[str, ...] = ()
    implemented: bool = True
    selectable: bool = True
    supported_languages: tuple[str, ...] = ()

    @property
    def supports_voice_clone(self) -> bool:
        """Backward-compatible name used by the voice runtime registry."""
        return self.supports_voice_cloning


def _catalog(category: str, *rows: tuple) -> dict[str, ProviderSpec]:
    """Build a provider catalogue from rows.

    Row shape: ``(provider, display_name, default_model, models, required_env, settings_attrs,
    {extras})``. A table instead of eleven near-identical ``ProviderSpec(category=..., ...)``
    blocks: the repetition tripped the repository's own anti-filler guard in
    ``tests/truth/test_no_filler.py``, and the guard was right.
    """
    catalog: dict[str, ProviderSpec] = {}
    for row in rows:
        provider, display_name, default_model, models, required_env, settings_attrs, *rest = row
        extras = dict(rest[0]) if rest and isinstance(rest[0], Mapping) else {}
        catalog[provider] = ProviderSpec(
            category=category,
            provider=provider,
            display_name=display_name,
            default_model=default_model,
            models=tuple(models),
            required_env=tuple(required_env),
            settings_attrs=tuple(settings_attrs),
            **extras,
        )
    return catalog


STT_PROVIDER_CATALOG: dict[str, ProviderSpec] = _catalog(
    "stt",
    ('deepgram', 'Deepgram Nova', 'nova-3', ('nova-3', 'nova-2', 'nova-2-medical', 'nova-2-phonecall'), ('DEEPGRAM_API_KEY',), ('deepgram_api_key',), {'required_distributions': ('deepgram-sdk',), 'est_ttfb_ms': 95, 'notes': 'Real Pipecat Deepgram streaming STT; PCM16 input at the pipeline rate.'}),
    ('elevenlabs', 'ElevenLabs Speech-to-Text', 'scribe_v1', ('scribe_v1',), ('ELEVENLABS_API_KEY',), ('elevenlabs_api_key',), {'est_ttfb_ms': 180, 'notes': 'Real Pipecat ElevenLabs segmented STT; provider language codes are validated by the P31 catalog.'}),
    # Current 3.6/3.7 IDs are accepted by our compatibility params even though
    # Pipecat 0.0.94's own Literal only knows the two legacy universal IDs.
    ('assemblyai', 'AssemblyAI Realtime Streaming', 'assemblyai-stt-3-7-realtime-agent', ('assemblyai-stt-3-7-realtime-agent', 'assemblyai-stt-3-7-realtime', 'universal-3-6-pro', 'universal-streaming-english', 'universal-streaming-multilingual'), ('ASSEMBLYAI_API_KEY',), ('assemblyai_api_key',), {'est_ttfb_ms': 140, 'notes': 'Real AssemblyAI WebSocket STT; current models use language_codes and turn-silence controls, legacy universal IDs remain explicit.', 'supported_languages': tuple(sorted(ASSEMBLYAI_SUPPORTED_LANGUAGE_CODES))}),
    ('openai_whisper', 'OpenAI Whisper / GPT-4o Transcribe', 'gpt-4o-transcribe', ('gpt-4o-transcribe', 'gpt-4o-mini-transcribe', 'whisper-1'), ('OPENAI_API_KEY',), ('openai_api_key',), {'required_distributions': ('openai',), 'est_ttfb_ms': 220, 'notes': 'Real OpenAI segmented transcription; audio is WAV-encoded by Pipecat.', 'aliases': ('openai', 'whisper')}),
    # Azure's baseline/dictation modes are SDK capabilities, not invented model IDs.
    ('azure', 'Azure Cognitive Services Speech STT', 'default', ('default', 'dictation'), ('AZURE_SPEECH_KEY', 'AZURE_SPEECH_REGION'), ('azure_speech_key', 'azure_speech_region'), {'required_distributions': ('azure-cognitiveservices-speech',), 'est_ttfb_ms': 150, 'notes': 'Real Azure Speech continuous recognition; custom endpoints require an explicit endpoint_id.'}),
    ('google', 'Google Cloud Speech-to-Text v2', 'latest_long', ('latest_long', 'latest_short', 'telephony'), ('GOOGLE_CREDENTIALS_JSON',), ('google_credentials_json',), {'required_distributions': ('google-cloud-speech', 'google-auth'), 'est_ttfb_ms': 165, 'notes': 'Real Google Cloud V2 streaming STT using service-account JSON or ADC.'}),
    ('soniox', 'Soniox real-time', 'stt-rt-v6', ('stt-rt-v6',), ('SONIOX_API_KEY',), ('soniox_api_key',), {'est_ttfb_ms': 110, 'notes': 'Real Soniox v6 WebSocket STT with documented endpoint controls.'}),
    # No offline model artifact is bundled.  Keep this visible but not selectable
    # rather than constructing a service that downloads or silently does nothing.
    ('whisper_local', 'Local Whisper (Faster-Whisper / MLX)', 'base', ('tiny', 'base', 'small', 'medium', 'large-v3-turbo'), ('WHISPER_LOCAL_ENABLED',), (), {'required_distributions': ('faster-whisper',), 'implemented': False, 'selectable': False, 'est_ttfb_ms': 260, 'notes': 'Not selectable in P30: no offline model artifact is bundled; enable only with an explicit local model.', 'aliases': ('local_whisper',)}),
)

TTS_PROVIDER_CATALOG: dict[str, ProviderSpec] = _catalog(
    "tts",
    ('elevenlabs', 'ElevenLabs', 'eleven_flash_v2_5', ('eleven_flash_v2', 'eleven_flash_v2_5', 'eleven_turbo_v2_5', 'eleven_multilingual_v2', 'eleven_v3'), ('ELEVENLABS_API_KEY',), ('elevenlabs_api_key',), {'supports_voice_cloning': True, 'est_ttfb_ms': 135, 'notes': 'Real Pipecat ElevenLabs WebSocket TTS with voice settings.'}),
    ('openai', 'OpenAI Audio TTS', 'gpt-4o-mini-tts', ('gpt-4o-mini-tts', 'tts-1', 'tts-1-hd'), ('OPENAI_API_KEY',), ('openai_api_key',), {'required_distributions': ('openai',), 'est_ttfb_ms': 180, 'notes': 'Real OpenAI TTS; fixed 24 kHz output is resampled to the pipeline rate.'}),
    ('deepgram', 'Deepgram Aura', 'aura-asteria-en', ('aura-asteria-en', 'aura-luna-en', 'aura-stella-en', 'aura-orion-en'), ('DEEPGRAM_API_KEY',), ('deepgram_api_key',), {'required_distributions': ('deepgram-sdk',), 'est_ttfb_ms': 110, 'notes': 'Real Deepgram Aura PCM TTS.'}),
    # PlayHT is retained only as migration information.  It is not operational.
    ('playht', 'PlayHT (shut down)', 'Play3.0-mini', ('Play3.0-mini', 'PlayDialog', 'PlayHT2.0-turbo'), ('PLAYHT_API_KEY', 'PLAYHT_USER_ID'), ('playht_api_key', 'playht_user_id'), {'supports_voice_cloning': True, 'implemented': False, 'selectable': False, 'est_ttfb_ms': 160, 'notes': 'PlayHT shut down on 2025-12-31; do not select or call this provider.'}),
    ('cartesia', 'Cartesia Sonic', 'sonic-3.6', ('sonic-3.6', 'sonic-3.5', 'sonic-3'), ('CARTESIA_API_KEY',), ('cartesia_api_key',), {'required_distributions': ('cartesia',), 'supports_voice_cloning': True, 'est_ttfb_ms': 90, 'notes': 'Real Cartesia WebSocket TTS using the current 2026-08-14 API shape.'}),
    ('minimax', 'MiniMax Speech', 'speech-02-hd', ('speech-02-hd', 'speech-02-turbo', 'speech-01-turbo'), ('MINIMAX_API_KEY', 'MINIMAX_GROUP_ID'), ('minimax_api_key', 'minimax_group_id'), {'est_ttfb_ms': 180, 'notes': 'Real MiniMax HTTP TTS; group id and voice id are required.'}),
    ('fish_audio', 'Fish Audio', 's2.1-pro', ('s2.1-pro', 's3-pro'), ('FISH_AUDIO_API_KEY', 'FISH_AUDIO_REFERENCE_ID'), ('fish_audio_api_key', 'fish_audio_reference_id'), {'required_distributions': ('ormsgpack',), 'supports_voice_cloning': True, 'est_ttfb_ms': 210, 'notes': 'Real Fish Audio WebSocket TTS; reference_id is required.'}),
    ('azure', 'Azure Neural TTS', 'en-US-SaraNeural', ('en-US-SaraNeural', 'en-US-AriaNeural', 'en-US-JennyNeural'), ('AZURE_SPEECH_KEY', 'AZURE_SPEECH_REGION'), ('azure_speech_key', 'azure_speech_region'), {'required_distributions': ('azure-cognitiveservices-speech',), 'est_ttfb_ms': 155, 'notes': 'Real Azure Neural streaming TTS with SSML prosody controls.'}),
    ('google', 'Google Cloud Text-to-Speech', 'en-US-Chirp3-HD-Charon', ('en-US-Chirp3-HD-Charon', 'en-US-Neural2-F'), ('GOOGLE_CREDENTIALS_JSON',), ('google_credentials_json',), {'required_distributions': ('google-cloud-texttospeech', 'google-auth'), 'est_ttfb_ms': 170, 'notes': 'Real Google Cloud HTTP TTS using service-account JSON or ADC.'}),
)

LLM_PROVIDER_CATALOG: dict[str, ProviderSpec] = _catalog(
    "llm",
    ('openai', 'OpenAI', 'gpt-4o-mini', ('gpt-4o-mini', 'gpt-4o', 'gpt-4.1-mini', 'gpt-4.1'), ('OPENAI_API_KEY',), ('openai_api_key',), {'supports_tool_calling': True, 'est_ttfb_ms': 210, 'notes': 'Fastest tool-calling and structured output for voice agents.'}),
    ('anthropic', 'Anthropic Claude', 'claude-haiku-4-5-20251001', ('claude-haiku-4-5-20251001', 'claude-3-5-haiku-latest', 'claude-3-5-sonnet-latest', 'claude-sonnet-4-5'), ('ANTHROPIC_API_KEY',), ('anthropic_api_key',), {'supports_tool_calling': True, 'est_ttfb_ms': 240, 'notes': 'Natural conversational tone and strong instruction adherence.'}),
    ('google', 'Google Gemini', 'gemini-2.0-flash', ('gemini-2.0-flash', 'gemini-2.0-flash-lite', 'gemini-1.5-pro'), ('GOOGLE_API_KEY',), ('google_api_key',), {'supports_tool_calling': True, 'est_ttfb_ms': 220, 'notes': 'Low-cost multimodal & multilingual reasoning.'}),
    ('groq', 'Groq LPU', 'llama-3.3-70b-versatile', ('llama-3.3-70b-versatile', 'llama-3.1-8b-instant', 'qwen-2.5-32b'), ('GROQ_API_KEY',), ('groq_api_key',), {'supports_tool_calling': True, 'est_ttfb_ms': 110, 'notes': 'Ultra-low-latency LPU inference with OpenAI-compatible tool calling.'}),
    ('azure_openai', 'Azure OpenAI', 'gpt-4o-mini', ('gpt-4o-mini', 'gpt-4o'), ('AZURE_OPENAI_API_KEY', 'AZURE_OPENAI_ENDPOINT'), ('azure_openai_api_key', 'azure_openai_endpoint'), {'supports_tool_calling': True, 'est_ttfb_ms': 220, 'notes': 'Enterprise Azure-hosted OpenAI deployments.', 'aliases': ('azure',)}),
    ('bedrock', 'AWS Bedrock', 'anthropic.claude-3-5-haiku-20241022-v1:0', ('anthropic.claude-3-5-haiku-20241022-v1:0', 'anthropic.claude-3-5-sonnet-20241022-v2:0', 'amazon.nova-lite-v1:0'), ('AWS_ACCESS_KEY_ID', 'AWS_SECRET_ACCESS_KEY'), ('aws_access_key_id', 'aws_secret_access_key'), {'supports_tool_calling': True, 'est_ttfb_ms': 260, 'notes': 'AWS Bedrock Converse streaming API.', 'aliases': ('aws_bedrock',)}),
    ('custom_openai', 'Custom OpenAI-Compatible Endpoint', 'default', ('default',), ('CUSTOM_OPENAI_API_KEY', 'CUSTOM_OPENAI_BASE_URL'), ('custom_openai_api_key', 'custom_openai_base_url'), {'supports_tool_calling': True, 'est_ttfb_ms': 250, 'notes': 'Any vLLM, Together, Fireworks, or self-hosted OpenAI-compatible server.', 'aliases': ('custom', 'vllm', 'together', 'fireworks')}),
)

S2S_PROVIDER_CATALOG: dict[str, ProviderSpec] = _catalog(
    "s2s",
    ('openai_realtime', 'OpenAI Realtime API (Speech-to-Speech)', 'gpt-4o-realtime-preview', ('gpt-4o-realtime-preview', 'gpt-4o-mini-realtime-preview'), ('OPENAI_API_KEY',), ('openai_api_key',), {'supports_tool_calling': True, 'est_ttfb_ms': 160, 'notes': 'Direct audio-in/audio-out WebSocket Speech-to-Speech model.', 'aliases': ('openai_s2s',)}),
    ('gemini_live', 'Google Gemini Multimodal Live (Speech-to-Speech)', 'gemini-2.0-flash-exp', ('gemini-2.0-flash-exp',), ('GOOGLE_API_KEY',), ('google_api_key',), {'supports_tool_calling': True, 'est_ttfb_ms': 180, 'notes': 'Bidirectional low-latency audio streaming with Gemini 2.0.', 'aliases': ('google_s2s', 'gemini_multimodal_live')}),
)

_CATALOGS: dict[str, dict[str, ProviderSpec]] = {
    "stt": STT_PROVIDER_CATALOG,
    "tts": TTS_PROVIDER_CATALOG,
    "llm": LLM_PROVIDER_CATALOG,
    "s2s": S2S_PROVIDER_CATALOG,
}


def resolve_provider_spec(category: str, provider: str) -> ProviderSpec:
    cat = (category or "").strip().lower()
    prov = (provider or "").strip().lower()
    catalog = _CATALOGS.get(cat)
    if catalog is None:
        raise ProviderNotConfigured(
            f"Unknown provider category {category!r}",
            provider=prov,
            category=cat,
        )
    if prov in catalog:
        return catalog[prov]
    for spec in catalog.values():
        if prov in spec.aliases:
            return spec
    raise ProviderNotConfigured(
        f"Unsupported {cat.upper()} provider {provider!r}; supported: {sorted(catalog)}",
        provider=prov,
        category=cat,
    )


def default_model_for_provider(category: str, provider: str) -> str:
    """Return a provider's own default without consulting credentials.

    Runtime snapshots may contain an empty model when the provider was changed.
    Resolving the catalog default here keeps builders from receiving a model
    belonging to a different vendor.
    """
    try:
        return resolve_provider_spec(category, provider).default_model
    except ProviderNotConfigured:
        return ""


def get_provider_credential(env_name: str, settings_attr: str | None = None, configured_settings: Any = settings) -> str:
    """Resolve a provider credential from `settings` or `os.environ`."""
    if settings_attr and hasattr(configured_settings, settings_attr):
        val = getattr(configured_settings, settings_attr, "")
        if isinstance(val, str) and val.strip():
            return val.strip()
    env_val = os.environ.get(env_name, "")
    if isinstance(env_val, str) and env_val.strip():
        return env_val.strip()
    return ""


def missing_provider_distributions(spec: ProviderSpec) -> tuple[str, ...]:
    """Return optional SDK distributions needed by this provider's real service."""
    missing: list[str] = []
    for distribution in spec.required_distributions:
        try:
            metadata.version(distribution)
        except metadata.PackageNotFoundError:
            missing.append(distribution)
    return tuple(missing)


def missing_provider_env(
    category: str,
    provider: str,
    *,
    configured_settings: Any = settings,
) -> tuple[str, ...]:
    spec = resolve_provider_spec(category, provider)
    if spec.provider == "google" and category in {"stt", "tts"}:
        # Google Cloud Speech and Text-to-Speech use service-account credentials,
        # not the separate Gemini ``google_api_key`` setting.
        from app.agent.providers.speech_common import google_credentials_available

        if not google_credentials_available(configured_settings):
            return ("GOOGLE_CREDENTIALS_JSON",)
        return ()
    if spec.provider == "whisper_local":
        enabled = getattr(configured_settings, "whisper_local_enabled", False)
        if isinstance(enabled, str):
            enabled = enabled.strip().lower() not in {"", "0", "false", "no", "off"}
        return () if enabled else ("WHISPER_LOCAL_ENABLED",)

    missing: list[str] = []
    for idx, env_name in enumerate(spec.required_env):
        attr = spec.settings_attrs[idx] if idx < len(spec.settings_attrs) else None
        if not get_provider_credential(env_name, attr, configured_settings):
            missing.append(env_name)
    return tuple(missing)


def is_provider_configured(
    category: str,
    provider: str,
    *,
    configured_settings: Any = settings,
) -> bool:
    """Whether a provider can be selected and built in this runtime."""
    try:
        spec = resolve_provider_spec(category, provider)
        if not spec.implemented or not spec.selectable:
            return False
        if missing_provider_distributions(spec):
            return False
        return not missing_provider_env(category, spec.provider, configured_settings=configured_settings)
    except ProviderNotConfigured:
        return False


def require_provider_configured(
    category: str,
    provider: str,
    *,
    configured_settings: Any = settings,
) -> ProviderSpec:
    spec = resolve_provider_spec(category, provider)
    if not spec.implemented or not spec.selectable:
        raise ProviderNotConfigured(
            f"{spec.display_name} ({spec.category}:{spec.provider}) is not implemented "
            "or selectable in this runtime",
            provider=spec.provider,
            category=spec.category,
        )
    dependencies = missing_provider_distributions(spec)
    if dependencies:
        raise ProviderNotConfigured(
            f"{spec.display_name} is missing required Python package(s): "
            f"{', '.join(dependencies)}",
            provider=spec.provider,
            category=spec.category,
            missing_distributions=dependencies,
        )
    missing = missing_provider_env(category, spec.provider, configured_settings=configured_settings)
    if missing:
        raise ProviderNotConfigured(
            f"{spec.display_name} ({spec.category}:{spec.provider}) is not configured; "
            f"missing environment variable(s): {', '.join(missing)}",
            provider=spec.provider,
            category=spec.category,
            missing_env=missing,
        )
    return spec


def list_provider_catalog(
    category: str | None = None,
    *,
    configured_settings: Any = settings,
) -> list[dict[str, Any]]:
    categories = [category.lower()] if category else ["stt", "tts", "llm", "s2s"]
    items: list[dict[str, Any]] = []
    for cat in categories:
        catalog = _CATALOGS.get(cat, {})
        for spec in catalog.values():
            missing = missing_provider_env(cat, spec.provider, configured_settings=configured_settings)
            dependencies = missing_provider_distributions(spec)
            configured = spec.implemented and not missing and not dependencies
            selectable = configured and spec.selectable
            if not spec.implemented:
                status = "unimplemented"
            elif not spec.selectable:
                status = "disabled"
            elif dependencies:
                status = "missing_dependency"
            elif missing:
                status = "not_configured"
            else:
                status = "selectable"
            try:
                from app.services.language_catalog_service import provider_language_codes

                language_codes = provider_language_codes(cat, spec.provider)
            except (ImportError, ValueError):
                language_codes = ()
            supported_languages = language_codes or spec.supported_languages
            items.append(
                {
                    "category": spec.category,
                    "provider": spec.provider,
                    "display_name": spec.display_name,
                    "default_model": spec.default_model,
                    "models": list(spec.models),
                    "required_env": list(spec.required_env),
                    "missing_env": list(missing),
                    "missing_distributions": list(dependencies),
                    "implemented": spec.implemented,
                    "configured": configured,
                    "selectable": selectable,
                    "status": status,
                    # Empty means not catalogued, never permission to guess a
                    # language or route a request anyway.
                    "supported_languages": list(supported_languages),
                    "language_status": "catalogued" if supported_languages else "not_catalogued",
                    "supports_streaming": spec.supports_streaming,
                    "supports_tool_calling": spec.supports_tool_calling,
                    "supports_multilingual": spec.supports_multilingual,
                    "supports_voice_cloning": spec.supports_voice_cloning,
                    "est_ttfb_ms": spec.est_ttfb_ms,
                    "notes": spec.notes,
                }
            )
    return items


# Compatibility exports used by the older voice-runtime registry.  New code
# should use resolve_provider_spec()/list_provider_catalog() directly.
PROVIDER_SPECS: dict[str, tuple[ProviderSpec, ...]] = {
    category: tuple(catalog.values()) for category, catalog in _CATALOGS.items()
}


def list_configured_providers(configured_settings: Any = settings) -> list[dict[str, Any]]:
    """Return only providers that are implemented and selectable in this runtime."""
    return [
        item
        for item in list_provider_catalog(configured_settings=configured_settings)
        if item["selectable"]
    ]
