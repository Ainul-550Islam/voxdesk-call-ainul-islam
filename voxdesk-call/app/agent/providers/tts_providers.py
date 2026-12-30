"""Multi-provider TTS builders with unified voice settings mapping (Sub-Phase 2C & 2G)."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from pipecat.processors.frame_processor import FrameProcessor
from pipecat.services.elevenlabs.tts import ElevenLabsTTSService

from app.agent.providers.registry import (
    get_provider_credential,
    require_provider_configured,
)
from app.agent.errors import ProviderConfigurationError
from app.agent.tts import SpeedAwareElevenLabsTTSService
from app.agent.voice_settings import map_voice_settings, normalize_speech_speed
from app.core.config import settings
from app.core.i18n import elevenlabs_options
from app.providers.compatibility import (
    load_service_class,
    pipecat_language,
    require_credentials_file,
)


def _azure_rate(speed: Any) -> str:
    """Azure SSML `rate` is a multiplier string ("1.05"), not ElevenLabs' 0.5-2.0 float."""
    try:
        value = float(speed)
    except (TypeError, ValueError):
        value = 1.0
    return f"{min(max(value, 0.5), 2.0):.2f}"


def _azure_volume(volume: Any) -> str:
    """Azure SSML `volume` is a relative percentage ("+20%"); 1.0 means unchanged."""
    try:
        value = float(volume)
    except (TypeError, ValueError):
        value = 1.0
    return f"{min(max(round((value - 1.0) * 100), -50), 50):+d}%"


def build_tts_provider(
    provider: str | None = None,
    *,
    model: str | None = None,
    voice_id: str | None = None,
    language: str = "en-US",
    sample_rate: int = 8000,
    voice_settings: dict[str, Any] | None = None,
    cfg: Any = None,
    configured_settings: Any = settings,
) -> FrameProcessor:
    """Build a Pipecat TTS processor for the requested provider (Sub-Phase 2C)."""
    if cfg is not None:
        provider = provider or getattr(cfg, "tts_provider", "elevenlabs")
        model = model or getattr(cfg, "tts_model", None)
        voice_id = voice_id if voice_id is not None else getattr(cfg, "voice_id", "")
        language = getattr(cfg, "language", language) or language
        if voice_settings is None:
            voice_settings = getattr(cfg, "voice_settings", None)

    spec = require_provider_configured(
        "tts", provider or "elevenlabs", configured_settings=configured_settings
    )
    resolved_model = model or spec.default_model
    raw_vs = dict(voice_settings or {})
    mapped = map_voice_settings(spec.provider, raw_vs)

    if spec.provider == "elevenlabs":
        api_key = get_provider_credential(
            "ELEVENLABS_API_KEY", "elevenlabs_api_key", configured_settings
        )
        opts = elevenlabs_options(language, voice_id or "")
        speed, _ = normalize_speech_speed(mapped.get("speed", 1.0))
        svc = SpeedAwareElevenLabsTTSService(
            api_key=api_key,
            voice_id=opts["voice_id"] or configured_settings.elevenlabs_voice_id,
            model=resolved_model or opts["model"],
            sample_rate=sample_rate,
            params=ElevenLabsTTSService.InputParams(
                stability=float(mapped.get("stability", 0.5)),
                similarity_boost=float(mapped.get("similarity_boost", 0.75)),
                style=float(mapped.get("style", 0.0)),
                use_speaker_boost=bool(mapped.get("use_speaker_boost", True)),
            ),
            speed=speed,
        )
        setattr(svc, "provider", "elevenlabs")
        setattr(svc, "mapped_settings", mapped)
        return svc

    if spec.provider == "openai":
        api_key = get_provider_credential(
            "OPENAI_API_KEY", "openai_api_key", configured_settings
        )
        resolved_voice = voice_id or "alloy"
        try:
            from pipecat.services.openai.tts import OpenAITTSService

            svc = OpenAITTSService(
                api_key=api_key,
                voice=resolved_voice,
                model=resolved_model,
                sample_rate=sample_rate,
            )
            setattr(svc, "provider", "openai")
            setattr(svc, "mapped_settings", mapped)
            return svc
        except Exception as exc:  # noqa: BLE001 - re-raised as a typed provider error
            raise ProviderConfigurationError(
                f"OpenAI TTS service could not be constructed: {type(exc).__name__}",
                provider="openai",
            ) from exc

    if spec.provider == "deepgram":
        api_key = get_provider_credential(
            "DEEPGRAM_API_KEY", "deepgram_api_key", configured_settings
        )
        resolved_voice = voice_id or resolved_model or "aura-asteria-en"
        try:
            from pipecat.services.deepgram.tts import DeepgramTTSService

            svc = DeepgramTTSService(
                api_key=api_key,
                voice=resolved_voice,
                sample_rate=sample_rate,
            )
            setattr(svc, "provider", "deepgram")
            setattr(svc, "mapped_settings", mapped)
            return svc
        except Exception as exc:  # noqa: BLE001 - re-raised as a typed provider error
            raise ProviderConfigurationError(
                f"Deepgram TTS service could not be constructed: {type(exc).__name__}",
                provider="deepgram",
            ) from exc

    if spec.provider == "azure":
        api_key = get_provider_credential(
            "AZURE_SPEECH_KEY", "azure_speech_key", configured_settings
        )
        region = get_provider_credential(
            "AZURE_SPEECH_REGION", "azure_speech_region", configured_settings
        )
        azure_tts_class = load_service_class(
            "azure",
            "pipecat.services.azure.tts",
            "AzureTTSService",
            required_module="azure.cognitiveservices.speech",
        )
        # Bengali has no ElevenLabs voice, so bn-BD is voiced here: the locale
        # catalogue stores `bn-BD-NabanitaNeural`, and Azure wants that exact name.
        resolved_voice = voice_id or resolved_model or "en-US-SaraNeural"
        params_class = getattr(azure_tts_class, "InputParams", None)
        params_kwargs: dict[str, Any] = {}
        if params_class is not None:
            language_code = str(getattr(configured_settings, "tts_language", "") or "")
            if language_code:
                params_kwargs["language"] = pipecat_language(language_code)
            params_kwargs["rate"] = _azure_rate(mapped.get("speed", 1.0))
            params_kwargs["volume"] = _azure_volume(mapped.get("volume", 1.0))
        svc = azure_tts_class(
            api_key=api_key,
            region=region,
            voice=resolved_voice,
            sample_rate=sample_rate,
            params=params_class(**params_kwargs) if params_class is not None else None,
        )
        setattr(svc, "provider", "azure")
        setattr(svc, "mapped_settings", mapped)
        return svc

    if spec.provider == "google":
        # Service-account credentials, not the GOOGLE_API_KEY Gemini uses.
        credentials_path = str(
            getattr(configured_settings, "google_credentials_json", "") or ""
        ).strip()
        if not credentials_path:
            raise ProviderConfigurationError(
                "Google TTS needs GOOGLE_CREDENTIALS_JSON (a service-account file)",
                provider="google",
            )
        google_tts_class = load_service_class(
            "google", "pipecat.services.google.tts", "GoogleHttpTTSService"
        )
        params_class = getattr(google_tts_class, "InputParams")
        svc = google_tts_class(
            credentials_path=require_credentials_file(credentials_path, "google"),
            voice_id=voice_id or resolved_model or "en-US-Chirp3-HD-Charon",
            sample_rate=sample_rate,
            params=params_class(speaking_rate=float(mapped.get("speed", 1.0))),
        )
        setattr(svc, "provider", "google")
        setattr(svc, "mapped_settings", mapped)
        return svc

    raise ProviderConfigurationError(
        f"{spec.display_name} ({spec.category}:{spec.provider}) has no TTS adapter; "
        "the registry should have hidden it",
        provider=spec.provider,
    )

# ---------------------------------------------------------------------------
# PART 12 (P12-09) — MiniMax, Fish Audio, ElevenLabs v3, Cartesia Sonic-3
# ---------------------------------------------------------------------------

#: What each provider can actually be asked to do. Emotion is not a capability every provider has:
#: sending a `style` parameter to a provider that ignores it produces a *silent* mismatch between
#: what the dashboard promises and what comes out of the speaker, so we track it explicitly.
@dataclass(frozen=True)
class TTSCapabilities:
    provider: str
    supports_emotion: bool
    supports_speed: bool
    supports_audio_tags: bool
    supports_cloning: bool
    supports_ssml: bool
    notes: str = ""


TTS_CAPABILITIES: dict[str, TTSCapabilities] = {
    "elevenlabs": TTSCapabilities(
        provider="elevenlabs",
        supports_emotion=True,
        supports_speed=True,
        # Only the v3 family reads inline audio tags like [sigh]; v2 models would read them aloud.
        supports_audio_tags=False,
        supports_cloning=True,
        supports_ssml=False,
        notes="Audio tags are v3-only; the flag is computed per model in build_tts_request().",
    ),
    "cartesia": TTSCapabilities(
        provider="cartesia",
        supports_emotion=True,
        supports_speed=True,
        supports_audio_tags=False,
        supports_cloning=True,
        supports_ssml=False,
        notes="sonic-3 adds emotion controls; sonic-2 only honours generation_config.speed.",
    ),
    "minimax": TTSCapabilities(
        provider="minimax",
        supports_emotion=True,
        supports_speed=True,
        supports_audio_tags=False,
        supports_cloning=True,
        supports_ssml=False,
        notes="Emotion is a first-class `emotion` field with a fixed enum.",
    ),
    "fish_audio": TTSCapabilities(
        provider="fish_audio",
        supports_emotion=False,
        supports_speed=True,
        supports_audio_tags=False,
        supports_cloning=True,
        supports_ssml=False,
        notes="Emotion comes from the cloned reference, not from a request field.",
    ),
    "openai": TTSCapabilities(
        provider="openai",
        supports_emotion=False,
        supports_speed=True,
        supports_audio_tags=False,
        supports_cloning=False,
        supports_ssml=False,
        notes="gpt-4o-mini-tts takes free-text instructions, not an emotion enum.",
    ),
    "deepgram": TTSCapabilities(
        provider="deepgram",
        supports_emotion=False,
        supports_speed=False,
        supports_audio_tags=False,
        supports_cloning=False,
        supports_ssml=False,
    ),
}


def capabilities_for(provider: str) -> TTSCapabilities:
    key = (provider or "").strip().lower()
    if key in TTS_CAPABILITIES:
        return TTS_CAPABILITIES[key]
    return TTSCapabilities(
        provider=key or "unknown",
        supports_emotion=False,
        supports_speed=False,
        supports_audio_tags=False,
        supports_cloning=False,
        supports_ssml=False,
        notes="provider not catalogued; assume no optional capability",
    )


#: MiniMax's emotion enum. Anything outside it is dropped rather than approximated, because
#: sending `emotion=excited` when the enum says `happy` is a 400 at call time.
MINIMAX_EMOTIONS: frozenset[str] = frozenset(
    {"happy", "sad", "angry", "fearful", "disgusted", "surprised", "neutral"}
)

#: The subset of ElevenLabs v3 audio tags we allow the expressive planner to emit.
ELEVENLABS_V3_TAGS: frozenset[str] = frozenset(
    {"sigh", "laugh", "cough", "gasp", "whisper", "long pause", "short pause", "breath"}
)


@dataclass(frozen=True)
class TTSRequest:
    """A provider request, as data.

    Built here rather than inside each SDK call so the wire shape can be asserted in a test with
    no network, and so a dashboard preview can show exactly what will be sent.
    """

    provider: str
    url: str
    headers: dict[str, str]
    payload: dict[str, Any]
    query: dict[str, str] = field(default_factory=dict)

    def as_dict(self) -> dict[str, Any]:
        return {
            "provider": self.provider,
            "url": self.url,
            "headers": {
                key: ("***" if key.lower() in {"authorization", "xi-api-key"} else value)
                for key, value in self.headers.items()
            },
            "payload": self.payload,
            "query": self.query,
        }


def _clamp_speed(value: float, *, low: float = 0.5, high: float = 2.0) -> float:
    return max(low, min(high, float(value)))


def build_tts_request(
    provider: str,
    *,
    text: str,
    voice_id: str,
    model: str = "",
    speed: float = 1.0,
    emotion: str = "",
    api_key: str = "",
    group_id: str = "",
    language: str = "en-US",
    sample_rate: int = 8000,
) -> TTSRequest:
    """Build the HTTP/WS request for one of the PART 12 providers.

    Unknown providers raise `ValueError`: silently returning an empty payload would push the
    failure into the audio path, where it is much harder to see.
    """
    key = (provider or "").strip().lower()
    spoken = str(text or "")
    caps = capabilities_for(key)
    emitted_emotion = str(emotion or "").strip().lower()
    if not caps.supports_emotion:
        emitted_emotion = ""

    if key == "minimax":
        payload: dict[str, Any] = {
            "model": model or "speech-02-hd",
            "text": spoken,
            "stream": True,
            "voice_setting": {
                "voice_id": voice_id,
                "speed": _clamp_speed(speed, low=0.5, high=2.0),
                "vol": 1.0,
                "pitch": 0,
            },
            "audio_setting": {
                "sample_rate": sample_rate,
                "bitrate": 128000,
                "format": "pcm",
                "channel": 1,
            },
        }
        if emitted_emotion in MINIMAX_EMOTIONS:
            payload["voice_setting"]["emotion"] = emitted_emotion
        return TTSRequest(
            provider="minimax",
            url="https://api.minimax.chat/v1/t2a_v2",
            headers={
                "Authorization": f"Bearer {api_key}",
                "Content-Type": "application/json",
            },
            payload=payload,
            query={"GroupId": group_id} if group_id else {},
        )

    if key == "fish_audio":
        return TTSRequest(
            provider="fish_audio",
            url="https://api.fish.audio/v1/tts",
            headers={
                "Authorization": f"Bearer {api_key}",
                "Content-Type": "application/json",
                "model": model or "fish-speech-1.5",
            },
            payload={
                "text": spoken,
                # Fish Audio clones by reference id; there is no emotion field to send.
                "reference_id": voice_id,
                "format": "pcm",
                "sample_rate": sample_rate,
                "normalize": True,
                "latency": "normal",
                **({"prosody": {"speed": _clamp_speed(speed)}} if speed != 1.0 else {}),
            },
        )

    if key == "elevenlabs":
        resolved_model = model or "eleven_turbo_v2_5"
        payload = {
            "text": spoken,
            "model_id": resolved_model,
            "voice_settings": {
                "stability": 0.5,
                "similarity_boost": 0.75,
                "speed": _clamp_speed(speed, low=0.7, high=1.2),
            },
            "output_format": f"pcm_{sample_rate}",
        }
        if emitted_emotion:
            # On v2 models `style` is a 0..1 exaggeration dial, not an emotion enum.
            payload["voice_settings"]["style"] = 0.6 if emitted_emotion != "neutral" else 0.0
        if resolved_model.startswith("eleven_v3"):
            tags_used = sorted(
                tag for tag in ELEVENLABS_V3_TAGS if f"[{tag}]" in spoken.lower()
            )
            payload["model_id"] = resolved_model
            payload["enable_audio_tags"] = bool(tags_used) or caps.supports_audio_tags
            if tags_used:
                payload["audio_tags"] = tags_used
        return TTSRequest(
            provider="elevenlabs",
            url=f"https://api.elevenlabs.io/v1/text-to-speech/{voice_id}/stream",
            headers={"xi-api-key": api_key, "Content-Type": "application/json"},
            payload=payload,
        )

    if key == "cartesia":
        resolved_model = model or "sonic-3"
        payload = {
            "model_id": resolved_model,
            "transcript": spoken,
            "voice": {"mode": "id", "id": voice_id},
            "output_format": {
                "container": "raw",
                "encoding": "pcm_s16le",
                "sample_rate": sample_rate,
            },
            "language": language.split("-")[0].lower(),
            "generation_config": {"speed": _clamp_speed(speed, low=0.6, high=1.5)},
        }
        if emitted_emotion and resolved_model.startswith("sonic-3"):
            payload["generation_config"]["emotion"] = emitted_emotion
        elif emitted_emotion:
            # sonic-2 has no emotion field; dropping it is the honest choice.
            payload["generation_config"].pop("emotion", None)
        return TTSRequest(
            provider="cartesia",
            url="https://api.cartesia.ai/tts/bytes",
            headers={
                "X-API-Key": api_key,
                "Cartesia-Version": "2025-04-16",
                "Content-Type": "application/json",
            },
            payload=payload,
        )

    raise ValueError(f"no TTS request builder for provider {provider!r}")

