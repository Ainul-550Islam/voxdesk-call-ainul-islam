"""Multi-provider TTS builders with unified voice settings mapping (Sub-Phase 2C & 2G)."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from pipecat.processors.frame_processor import FrameProcessor
from pipecat.services.elevenlabs.tts import ElevenLabsTTSService

from app.agent.errors import ProviderInvalidRequestError, UnsupportedProviderFeatureError
from app.agent.providers.registry import (
    get_provider_credential,
    require_provider_configured,
    resolve_provider_spec,
)
from app.agent.providers.speech_common import (
    mark_provider,
    parse_language,
    require_mapped_language,
)
from app.agent.tts import SpeedAwareElevenLabsTTSService
from app.agent.voice_settings import map_voice_settings, normalize_speech_speed
from app.core.config import settings
from app.core.i18n import elevenlabs_options


# Sonic 3's documented generation_config.emotion values.  Keeping this list
# explicit prevents a free-form style label from becoming a provider 400.
MULTILINGUAL_LANGUAGE_CODES = frozenset({"multi", "auto", "multilingual"})
ELEVENLABS_MULTILINGUAL_MODELS = frozenset(
    {"eleven_flash_v2_5", "eleven_multilingual_v2", "eleven_v3"}
)


CARTESIA_EMOTIONS = frozenset({
    "neutral", "happy", "excited", "enthusiastic", "elated", "euphoric",
    "triumphant", "amazed", "surprised", "flirtatious", "curious", "content",
    "peaceful", "serene", "calm", "grateful", "affectionate", "trust",
    "sympathetic", "anticipation", "mysterious", "angry", "mad", "outraged",
    "frustrated", "agitated", "threatened", "disgusted", "contempt", "envious",
    "sarcastic", "ironic", "sad", "dejected", "melancholic", "disappointed",
    "hurt", "guilty", "bored", "tired", "rejected", "nostalgic", "wistful",
    "apologetic", "hesitant", "insecure", "confused", "resigned", "anxious",
    "panicked", "alarmed", "scared", "proud", "confident", "distant",
    "skeptical", "contemplative", "determined",
})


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
    """Build a real Pipecat TTS service or fail before any network call."""
    requested_language = str(language or "en-US")
    provider_language = requested_language
    if cfg is not None:
        provider = provider or getattr(cfg, "tts_provider", "elevenlabs")
        model = model or getattr(cfg, "tts_model", None)
        voice_id = voice_id if voice_id is not None else getattr(cfg, "voice_id", "")
        requested_language = str(getattr(cfg, "language", None) or requested_language)
        provider_language = str(getattr(cfg, "tts_language", None) or requested_language)
        if voice_settings is None:
            voice_settings = getattr(cfg, "voice_settings", None)

    requested_provider = provider or "elevenlabs"
    spec = resolve_provider_spec("tts", requested_provider)
    multilingual_request = provider_language.strip().lower() in MULTILINGUAL_LANGUAGE_CODES
    if (
        not multilingual_request
        and spec.provider != "playht"
        and spec.implemented
        and spec.selectable
    ):
        from app.services.language_catalog_service import require_provider_language

        require_provider_language("tts", spec.provider, provider_language)
    spec = require_provider_configured(
        "tts", spec.provider, configured_settings=configured_settings
    )
    if multilingual_request and spec.provider != "elevenlabs":
        raise UnsupportedProviderFeatureError(
            f"{spec.provider} requires a concrete TTS language; automatic language routing is not configured",
            provider=spec.provider,
        )
    if multilingual_request and not model:
        resolved_model = "eleven_multilingual_v2"
    else:
        resolved_model = model or spec.default_model
    if resolved_model not in spec.models:
        raise ProviderInvalidRequestError(
            f"Unsupported {spec.provider} TTS model/voice {resolved_model!r}; "
            f"expected one of {list(spec.models)}",
            provider=spec.provider,
        )
    if spec.provider == "elevenlabs" and not multilingual_request:
        base_language = requested_language.split("-", 1)[0].lower()
        if base_language != "en" and resolved_model not in ELEVENLABS_MULTILINGUAL_MODELS:
            raise UnsupportedProviderFeatureError(
                f"ElevenLabs model {resolved_model!r} is not configured for {base_language!r}; "
                "choose a multilingual model or voice",
                provider=spec.provider,
            )
    raw_vs = dict(voice_settings or {})
    mapped = map_voice_settings(spec.provider, raw_vs)
    language_enum = (
        parse_language("en", provider=spec.provider)
        if multilingual_request
        else parse_language(provider_language, provider=spec.provider)
    )
    speed = float(mapped.get("speed", raw_vs.get("speed", 1.0)))

    if spec.provider == "elevenlabs":
        opts = elevenlabs_options(language_enum.value, voice_id or "")
        speed, _ = normalize_speech_speed(speed)
        svc = SpeedAwareElevenLabsTTSService(
            api_key=get_provider_credential(
                "ELEVENLABS_API_KEY", "elevenlabs_api_key", configured_settings
            ),
            voice_id=opts["voice_id"] or getattr(configured_settings, "elevenlabs_voice_id", ""),
            model=resolved_model,
            sample_rate=sample_rate,
            params=ElevenLabsTTSService.InputParams(
                language=language_enum,
                stability=float(mapped.get("stability", 0.5)),
                similarity_boost=float(mapped.get("similarity_boost", 0.75)),
                style=float(mapped.get("style", 0.0)),
                use_speaker_boost=bool(mapped.get("use_speaker_boost", True)),
            ),
            speed=speed,
        )
        return mark_provider(svc, "elevenlabs", mapped_settings=mapped)

    if spec.provider == "openai":
        from pipecat.services.openai.tts import OpenAITTSService
        from app.agent.providers.openai_tts_service import VoxDeskOpenAITTSService

        svc = VoxDeskOpenAITTSService(
            api_key=get_provider_credential("OPENAI_API_KEY", "openai_api_key", configured_settings),
            voice=voice_id or "alloy",
            model=resolved_model,
            output_sample_rate=sample_rate,
            params=OpenAITTSService.InputParams(speed=speed),
        )
        return mark_provider(svc, "openai", mapped_settings=mapped)

    if spec.provider == "deepgram":
        from pipecat.services.deepgram.tts import DeepgramTTSService

        svc = DeepgramTTSService(
            api_key=get_provider_credential(
                "DEEPGRAM_API_KEY", "deepgram_api_key", configured_settings
            ),
            voice=voice_id or resolved_model,
            sample_rate=sample_rate,
            encoding="linear16",
        )
        return mark_provider(svc, "deepgram", mapped_settings=mapped)

    if spec.provider == "playht":
        raise UnsupportedProviderFeatureError(
            "PlayHT shut down on 2025-12-31 and is not selectable",
            provider=spec.provider,
        )

    if spec.provider == "cartesia":
        from pipecat.services.cartesia.tts import CartesiaTTSService, GenerationConfig
        from app.agent.providers.cartesia_service import VoxDeskCartesiaTTSService

        # Sonic 3 generation controls are explicit provider fields.  In
        # particular, do not translate ElevenLabs ``style`` into a fake
        # positivity:* emotion or send dB gain as a linear volume multiplier.
        emotion = mapped.get("emotion")
        if emotion is not None and not resolved_model.startswith("sonic-3"):
            raise UnsupportedProviderFeatureError(
                "This Cartesia model does not support generation_config.emotion",
                provider=spec.provider,
            )
        if emotion is not None:
            if not isinstance(emotion, str):
                raise ProviderInvalidRequestError(
                    "Cartesia emotion must be one string, not a list or object",
                    provider=spec.provider,
                )
            emotion = emotion.strip().lower()
            if emotion not in CARTESIA_EMOTIONS:
                raise ProviderInvalidRequestError(
                    f"Unsupported Cartesia emotion {emotion!r}", provider=spec.provider
                )
        generation_volume = mapped.get("generation_volume")
        if generation_volume is not None:
            try:
                generation_volume = float(generation_volume)
            except (TypeError, ValueError):
                raise ProviderInvalidRequestError(
                    "Cartesia generation_volume must be a number between 0.5 and 2.0",
                    provider=spec.provider,
                ) from None
            if not 0.5 <= generation_volume <= 2.0:
                raise ProviderInvalidRequestError(
                    "Cartesia generation_volume must be between 0.5 and 2.0",
                    provider=spec.provider,
                )
        elif mapped.get("volume_gain_db", 0.0):
            raise UnsupportedProviderFeatureError(
                "Cartesia uses generation_config.volume, not volume_gain_db; "
                "set voice_settings.generation_volume explicitly",
                provider=spec.provider,
            )
        generation = GenerationConfig(
            speed=speed,
            volume=generation_volume,
            emotion=emotion,
        )
        svc = VoxDeskCartesiaTTSService(
            api_key=get_provider_credential(
                "CARTESIA_API_KEY", "cartesia_api_key", configured_settings
            ),
            # Documented Cartesia Skylar voice ID; callers can supply their own.
            voice_id=voice_id or "db6b0ed5-d5d3-463d-ae85-518a07d3c2b4",
            model=resolved_model,
            cartesia_version="2026-08-14",
            sample_rate=sample_rate,
            encoding="pcm_s16le",
            container="raw",
            params=CartesiaTTSService.InputParams(
                language=language_enum,
                generation_config=generation,
            ),
        )
        return mark_provider(svc, "cartesia", mapped_settings=mapped)

    if spec.provider == "minimax":
        from pipecat.services.minimax.tts import MiniMaxHttpTTSService
        from app.agent.providers.minimax_service import VoxDeskMiniMaxTTSService

        emotion = raw_vs.get("emotion")
        if emotion and str(emotion).lower() not in MINIMAX_EMOTIONS:
            raise ProviderInvalidRequestError(
                f"Unsupported MiniMax emotion {emotion!r}", provider=spec.provider
            )
        group_id = get_provider_credential(
            "MINIMAX_GROUP_ID", "minimax_group_id", configured_settings
        )
        if not group_id:
            raise ProviderInvalidRequestError(
                "MiniMax requires MINIMAX_GROUP_ID", provider=spec.provider
            )
        svc = VoxDeskMiniMaxTTSService(
            api_key=get_provider_credential("MINIMAX_API_KEY", "minimax_api_key", configured_settings),
            group_id=group_id,
            model=resolved_model,
            voice_id=voice_id or "Calm_Woman",
            sample_rate=sample_rate,
            params=MiniMaxHttpTTSService.InputParams(
                language=language_enum,
                speed=max(0.5, min(2.0, speed)),
                volume=max(0.0, min(10.0, float(raw_vs.get("volume", 1.0)))),
                pitch=int(raw_vs.get("pitch_semitones", 0)),
                emotion=str(emotion).lower() if emotion else None,
            ),
        )
        return mark_provider(svc, "minimax", mapped_settings=mapped)

    if spec.provider == "fish_audio":
        from pipecat.services.fish.tts import FishAudioTTSService

        reference_id = voice_id or get_provider_credential(
            "FISH_AUDIO_REFERENCE_ID", "fish_audio_reference_id", configured_settings
        )
        if not reference_id:
            raise ProviderInvalidRequestError(
                "Fish Audio requires a reference_id voice model", provider=spec.provider
            )
        svc = FishAudioTTSService(
            api_key=get_provider_credential(
                "FISH_AUDIO_API_KEY", "fish_audio_api_key", configured_settings
            ),
            reference_id=reference_id,
            model_id=resolved_model,
            output_format="pcm",
            sample_rate=sample_rate,
            params=FishAudioTTSService.InputParams(
                language=language_enum,
                prosody_speed=max(0.5, min(2.0, speed)),
            ),
        )
        return mark_provider(svc, "fish_audio", mapped_settings=mapped, reference_id=reference_id)

    if spec.provider == "azure":
        from pipecat.services.azure.common import language_to_azure_language
        from pipecat.services.azure.tts import AzureTTSService

        language_enum = require_mapped_language(
            language_enum, provider=spec.provider, mapper=language_to_azure_language
        )
        volume_gain = float(mapped.get("volume_gain_db", 0.0))
        params = AzureTTSService.InputParams(
            language=language_enum,
            rate=mapped.get("rate"),
            pitch=mapped.get("pitch"),
            volume=f"{volume_gain:+g}dB" if volume_gain else None,
        )
        svc = AzureTTSService(
            api_key=get_provider_credential(
                "AZURE_SPEECH_KEY", "azure_speech_key", configured_settings
            ),
            region=get_provider_credential(
                "AZURE_SPEECH_REGION", "azure_speech_region", configured_settings
            ),
            voice=voice_id or resolved_model,
            sample_rate=sample_rate,
            params=params,
        )
        return mark_provider(svc, "azure", mapped_settings=mapped)

    if spec.provider == "google":
        from pipecat.services.google.tts import language_to_google_tts_language
        from app.agent.providers.google_tts_service import VoxDeskGoogleHttpTTSService
        from app.agent.providers.speech_common import google_credential_options

        language_enum = require_mapped_language(
            language_enum, provider=spec.provider, mapper=language_to_google_tts_language
        )
        resolved_voice = voice_id or resolved_model
        is_chirp = "chirp" in resolved_voice.lower() or "journey" in resolved_voice.lower()
        speaking_rate = max(0.25, min(2.0, speed)) if is_chirp else None
        rate = None if is_chirp else f"{max(0.25, min(2.0, speed)) * 100:g}%"
        pitch_semitones = float(raw_vs.get("pitch_semitones", 0.0))
        pitch = f"{pitch_semitones:+g}st" if pitch_semitones else None
        volume_gain = float(raw_vs.get("volume_gain_db", 0.0))
        svc = VoxDeskGoogleHttpTTSService(
            **google_credential_options(configured_settings),
            voice_id=resolved_voice,
            sample_rate=sample_rate,
            params=VoxDeskGoogleHttpTTSService.InputParams(
                language=language_enum,
                speaking_rate=speaking_rate,
                rate=rate,
                pitch=pitch,
                volume=f"{volume_gain:+g}dB" if volume_gain else None,
            ),
        )
        return mark_provider(svc, "google", mapped_settings=mapped)

    raise UnsupportedProviderFeatureError(
        f"TTS provider {spec.provider!r} has no real implementation",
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
                key: ("***" if key.lower() in {"authorization", "xi-api-key", "x-api-key"} else value)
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
        resolved_model = model or "sonic-3.6"
        payload = {
            "model_id": resolved_model,
            "transcript": spoken,
            # Current Cartesia HTTP and WebSocket APIs use a string voice ID;
            # the old {mode:id,id:...} object belongs to older API versions.
            "voice": voice_id,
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
            # Older Sonic models do not accept generation_config.emotion.
            payload["generation_config"].pop("emotion", None)
        headers = {
            "Cartesia-Version": "2026-08-14",
            "Content-Type": "application/json",
        }
        if api_key:
            # HTTP bytes authentication; WebSocket uses X-API-Key in the live
            # adapter.  Both are documented server-side options.
            headers["Authorization"] = f"Bearer {api_key}"
        return TTSRequest(
            provider="cartesia",
            url="https://api.cartesia.ai/tts/bytes",
            headers=headers,
            payload=payload,
        )

    raise ValueError(f"no TTS request builder for provider {provider!r}")

