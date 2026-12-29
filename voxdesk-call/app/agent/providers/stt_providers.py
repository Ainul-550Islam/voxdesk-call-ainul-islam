"""Multi-provider STT builders with keyword boosting support (Sub-Phase 2C)."""

from __future__ import annotations

import base64
import json
from dataclasses import dataclass
from typing import Any, Callable, Sequence

from pipecat.frames.frames import Frame
from pipecat.processors.frame_processor import FrameProcessor

from app.agent.errors import ProviderInvalidRequestError, UnsupportedProviderFeatureError
from app.agent.providers.registry import (
    get_provider_credential,
    require_provider_configured,
    resolve_provider_spec,
)
from app.agent.providers.assemblyai_common import (
    ASSEMBLYAI_CURRENT_MODELS,
    ASSEMBLYAI_SUPPORTED_LANGUAGE_CODES,
)
from app.agent.providers.speech_common import (
    mark_provider,
    parse_language,
    raw_keyword_terms,
    require_mapped_language,
)
from app.core.config import settings
from app.core.i18n import deepgram_options
from app.providers.compatibility import require_deepgram


def format_boosted_keywords(
    boosted_keywords: Sequence[tuple[str, float]] | Sequence[Any] | None,
) -> list[str]:
    """Convert `[(word, boost), ...]` into Deepgram `["word:boost", ...]` wire format."""
    if not boosted_keywords:
        return []
    out: list[str] = []
    for item in boosted_keywords:
        if isinstance(item, (list, tuple)) and len(item) >= 2:
            word = str(item[0]).strip()
            boost = float(item[1])
            if word:
                out.append(f"{word}:{boost:g}")
        elif isinstance(item, dict):
            word = str(item.get("word") or item.get("keyword") or "").strip()
            boost = float(item.get("boost") or item.get("intensifier") or 2.0)
            if word:
                out.append(f"{word}:{boost:g}")
        elif isinstance(item, str) and item.strip():
            raw = item.strip()
            out.append(raw if ":" in raw else f"{raw}:2")
    return out


def build_stt_provider(
    provider: str | None = None,
    *,
    model: str | None = None,
    language: str = "en-US",
    sample_rate: int = 8000,
    boosted_keywords: Sequence[tuple[str, float]] | None = None,
    cfg: Any = None,
    configured_settings: Any = settings,
    endpointing_mode: str | None = None,
    medical: bool = False,
) -> FrameProcessor:
    """Build a real Pipecat STT service or fail before any network call.

    The old adapter returned audio unchanged.  That path is intentionally gone:
    every selectable provider below owns an actual transcription implementation.
    """
    medical_terms: Sequence[str] | None = None
    requested_language = str(language or "en-US")
    provider_language = requested_language
    if cfg is not None:
        provider = provider or getattr(cfg, "stt_provider", "deepgram")
        model = model or getattr(cfg, "stt_model", None)
        requested_language = str(getattr(cfg, "language", None) or requested_language)
        provider_language = str(getattr(cfg, "stt_language", None) or requested_language)
        endpointing_mode = endpointing_mode or getattr(cfg, "stt_endpointing_mode", None)
        medical = bool(medical or getattr(cfg, "stt_medical_vocabulary", False))
        medical_terms = getattr(cfg, "stt_medical_terms", None)
        if boosted_keywords is None:
            boosted_keywords = getattr(cfg, "boosted_keywords", None)

    requested_provider = provider or "deepgram"
    spec = resolve_provider_spec("stt", requested_provider)
    language_value = provider_language
    multilingual_request = language_value.strip().lower() in {"multi", "auto", "multilingual"}
    if not multilingual_request and spec.implemented and spec.selectable:
        # Validate against the provider's explicit map before checking
        # credentials or constructing a client.  Pipecat mapper fallbacks must
        # never turn an unsupported language into a provider request.  The
        # runtime profile carries the Pipecat locale; the provider mapper turns
        # it into the vendor's wire code (for example ElevenLabs' ``amh``).
        from app.services.language_catalog_service import require_provider_language

        require_provider_language("stt", spec.provider, provider_language)
    spec = require_provider_configured(
        "stt", spec.provider, configured_settings=configured_settings
    )
    resolved_model = model or spec.default_model
    if resolved_model not in spec.models:
        raise ProviderInvalidRequestError(
            f"Unsupported {spec.provider} STT model {resolved_model!r}; "
            f"expected one of {list(spec.models)}",
            provider=spec.provider,
        )
    kw_list = format_boosted_keywords(boosted_keywords)
    keyword_terms = raw_keyword_terms(boosted_keywords)
    endpoint_ms = endpointing_ms(endpointing_mode)
    medical_terms = medical_vocabulary(medical, language=requested_language, extra_terms=medical_terms)
    assemblyai_multilingual = (
        spec.provider == "assemblyai" and resolved_model in ASSEMBLYAI_CURRENT_MODELS
    )
    if multilingual_request and spec.provider != "deepgram" and not assemblyai_multilingual:
        raise UnsupportedProviderFeatureError(
            f"{spec.provider} requires a concrete language; automatic routing is P31",
            provider=spec.provider,
        )
    language_enum = (
        parse_language("en", provider=spec.provider)
        if multilingual_request
        else parse_language(provider_language, provider=spec.provider)
    )

    if spec.provider == "deepgram":
        api_key = get_provider_credential(
            "DEEPGRAM_API_KEY", "deepgram_api_key", configured_settings
        )
        service_class, live_options_class = require_deepgram()
        stt_opts = deepgram_options(language_enum.value, resolved_model)
        if multilingual_request:
            stt_opts = {
                **stt_opts,
                "model": resolved_model,
                "language": "multi",
                "filler_words": False,
            }
        live_kwargs: dict[str, Any] = {
            # AudioRawFrame contains signed 16-bit PCM, not mu-law bytes.
            "encoding": "linear16",
            "sample_rate": sample_rate,
            "punctuate": stt_opts["punctuate"],
            "interim_results": True,
            "endpointing": endpoint_ms,
            "smart_format": stt_opts["smart_format"],
            "filler_words": stt_opts["filler_words"],
            "language": stt_opts["language"],
            "model": stt_opts["model"],
        }
        if medical_terms and str(resolved_model).startswith("nova-3"):
            live_kwargs["keyterm"] = list(medical_terms)
        if kw_list:
            live_kwargs["keywords"] = kw_list
        svc = service_class(
            api_key=api_key,
            sample_rate=sample_rate,
            live_options=live_options_class(**live_kwargs),
        )
        return mark_provider(svc, "deepgram", keywords=kw_list)

    if spec.provider == "elevenlabs":
        import aiohttp
        from pipecat.frames.frames import CancelFrame, EndFrame
        from pipecat.services.elevenlabs.stt import (
            ElevenLabsSTTService,
            language_to_elevenlabs_language,
        )

        language_enum = require_mapped_language(
            language_enum,
            provider=spec.provider,
            mapper=language_to_elevenlabs_language,
        )

        class SessionOwnedElevenLabsSTTService(ElevenLabsSTTService):
            """Real ElevenLabs STT with an owned HTTP session lifecycle."""

            def __init__(self, **kwargs: Any) -> None:
                self._owns_voxdesk_session = True
                super().__init__(aiohttp_session=aiohttp.ClientSession(), **kwargs)

            async def _close_voxdesk_session(self) -> None:
                if not self._session.closed:
                    await self._session.close()

            async def stop(self, frame: EndFrame) -> None:
                await super().stop(frame)
                await self._close_voxdesk_session()

            async def cancel(self, frame: CancelFrame) -> None:
                await super().cancel(frame)
                await self._close_voxdesk_session()

        svc = SessionOwnedElevenLabsSTTService(
            api_key=get_provider_credential(
                "ELEVENLABS_API_KEY", "elevenlabs_api_key", configured_settings
            ),
            model=resolved_model,
            sample_rate=sample_rate,
            params=ElevenLabsSTTService.InputParams(language=language_enum),
        )
        return mark_provider(svc, "elevenlabs", keywords=kw_list)

    if spec.provider == "assemblyai":
        from app.agent.providers.assemblyai_service import (
            VoxDeskAssemblyAIConnectionParams,
            VoxDeskAssemblyAISTTService,
        )

        base_language = language_enum.value.split("-", 1)[0].lower()
        terms = list(dict.fromkeys([*keyword_terms, *medical_terms]))
        if resolved_model in ASSEMBLYAI_CURRENT_MODELS:
            # Current models steer with language_codes.  A single code is a
            # bias for a known language; omit it for native code-switching.
            language_codes = None
            if not multilingual_request:
                if base_language not in ASSEMBLYAI_SUPPORTED_LANGUAGE_CODES:
                    raise UnsupportedProviderFeatureError(
                        f"AssemblyAI {resolved_model} does not support {base_language!r}",
                        provider=spec.provider,
                    )
                language_codes = [base_language]
            timing = assemblyai_endpointing_preset(endpointing_mode)
            connection = VoxDeskAssemblyAIConnectionParams(
                sample_rate=sample_rate,
                encoding="pcm_s16le",
                speech_model=resolved_model,
                language_codes=language_codes,
                keyterms_prompt=terms or None,
                **timing,
            )
        else:
            # Preserve explicit legacy configurations without sending the
            # current-only language_codes field to those models.
            if resolved_model == "universal-streaming-english" and base_language != "en":
                raise UnsupportedProviderFeatureError(
                    "AssemblyAI universal-streaming-english supports English only",
                    provider=spec.provider,
                )
            if resolved_model == "universal-streaming-multilingual" and base_language not in {
                "en", "es", "de", "fr", "pt", "it"
            }:
                raise UnsupportedProviderFeatureError(
                    f"AssemblyAI universal-streaming-multilingual does not support {base_language!r}",
                    provider=spec.provider,
                )
            connection = VoxDeskAssemblyAIConnectionParams(
                sample_rate=sample_rate,
                encoding="pcm_s16le",
                speech_model=resolved_model,
                formatted_finals=True,
                language="en" if resolved_model == "universal-streaming-english" else None,
                keyterms_prompt=terms or None,
                max_turn_silence=endpoint_ms,
            )
        svc = VoxDeskAssemblyAISTTService(
            api_key=get_provider_credential(
                "ASSEMBLYAI_API_KEY", "assemblyai_api_key", configured_settings
            ),
            language=language_enum,
            connection_params=connection,
        )
        return mark_provider(svc, "assemblyai", keywords=kw_list)

    if spec.provider == "openai_whisper":
        from pipecat.services.openai.stt import OpenAISTTService

        terms = list(dict.fromkeys([*keyword_terms, *medical_terms]))
        svc = OpenAISTTService(
            api_key=get_provider_credential(
                "OPENAI_API_KEY", "openai_api_key", configured_settings
            ),
            model=resolved_model,
            language=language_enum,
            sample_rate=sample_rate,
            prompt=" ".join(terms) if terms else None,
        )
        return mark_provider(svc, "openai_whisper", keywords=kw_list)

    if spec.provider == "azure":
        from pipecat.services.azure.common import language_to_azure_language
        from pipecat.services.azure.stt import AzureSTTService

        language_enum = require_mapped_language(
            language_enum,
            provider=spec.provider,
            mapper=language_to_azure_language,
        )
        if resolved_model not in {"default", "dictation"}:
            raise ProviderInvalidRequestError(
                "Azure STT accepts default or dictation; custom model names are not endpoint IDs",
                provider=spec.provider,
            )
        svc = AzureSTTService(
            api_key=get_provider_credential(
                "AZURE_SPEECH_KEY", "azure_speech_key", configured_settings
            ),
            region=get_provider_credential(
                "AZURE_SPEECH_REGION", "azure_speech_region", configured_settings
            ),
            language=language_enum,
            sample_rate=sample_rate,
        )
        if resolved_model == "dictation":
            svc._speech_config.enable_dictation()
        return mark_provider(svc, "azure", keywords=kw_list)

    if spec.provider == "google":
        from pipecat.services.google.stt import (
            GoogleSTTService,
            language_to_google_stt_language,
        )
        from app.agent.providers.speech_common import google_credential_options

        language_enum = require_mapped_language(
            language_enum,
            provider=spec.provider,
            mapper=language_to_google_stt_language,
        )
        svc = GoogleSTTService(
            **google_credential_options(configured_settings),
            location=getattr(configured_settings, "google_cloud_location", "global") or "global",
            sample_rate=sample_rate,
            params=GoogleSTTService.InputParams(
                languages=[language_enum],
                model=resolved_model,
            ),
        )
        return mark_provider(svc, "google", keywords=kw_list)

    if spec.provider == "soniox":
        from pipecat.services.soniox.stt import SonioxContextObject, SonioxInputParams
        from app.agent.providers.soniox_service import VoxDeskSonioxSTTService

        allowed = getattr(cfg, "allowed_languages", ()) if cfg is not None else ()
        hints = [language_enum]
        if allowed:
            hints = [
                parse_language(code, provider=spec.provider)
                for code in allowed
                if str(code).strip().lower() not in {"multi", "auto", "multilingual"}
            ] or [language_enum]
        terms = list(dict.fromkeys([*keyword_terms, *medical_terms]))
        params = SonioxInputParams(
            model=resolved_model,
            audio_format="pcm_s16le",
            num_channels=1,
            language_hints=hints,
            context=SonioxContextObject(terms=terms) if terms else None,
            client_reference_id=getattr(cfg, "stt_client_reference_id", "") or None,
        )
        endpoint = soniox_endpointing_preset(endpointing_mode)
        svc = VoxDeskSonioxSTTService(
            api_key=get_provider_credential("SONIOX_API_KEY", "soniox_api_key", configured_settings),
            sample_rate=sample_rate,
            params=params,
            endpoint_sensitivity=float(endpoint["endpoint_sensitivity"]),
            max_endpoint_delay_ms=int(endpoint["max_endpoint_delay_ms"]),
        )
        return mark_provider(svc, "soniox", keywords=kw_list)

    # Registry validation makes this unreachable for the current catalog.  Keep
    # a fail-closed guard for future catalog entries rather than a pass-through.
    raise UnsupportedProviderFeatureError(
        f"STT provider {spec.provider!r} has no real implementation",
        provider=spec.provider,
    )

# ---------------------------------------------------------------------------
# PART 12 (P12-08) — endpointing presets, medical vocabulary, Soniox
# ---------------------------------------------------------------------------

#: Deepgram's `endpointing` parameter is silence in milliseconds before an utterance is closed.
#: These are the three positions we expose; they are deliberately a small set, because every extra
#: preset is another combination nobody tests. `default` is the value the pipeline shipped with.
ENDPOINTING_PRESETS: dict[str, int] = {
    "default": 250,
    "accuracy": 400,
    "latency": 100,
}


def endpointing_ms(mode: str | None) -> int:
    """Resolve an endpointing preset to the Deepgram millisecond value.

    An unknown mode raises rather than falling back: a typo in a config should fail the publish,
    not silently pick a different responsiveness than the customer asked for.
    """
    key = (mode or "default").strip().lower()
    if key not in ENDPOINTING_PRESETS:
        raise ValueError(
            f"unknown stt_endpointing_mode {mode!r}; expected one of {sorted(ENDPOINTING_PRESETS)}"
        )
    return ENDPOINTING_PRESETS[key]


# AssemblyAI's current agent presets use content-aware turns rather than the
# old universal model's confidence threshold.  Keep the same public mode names
# while mapping them to documented min/max silence values.
ASSEMBLYAI_ENDPOINTING_PRESETS: dict[str, dict[str, int]] = {
    "default": {"min_turn_silence": 128, "max_turn_silence": 1280},
    "accuracy": {"min_turn_silence": 512, "max_turn_silence": 1280},
    "latency": {"min_turn_silence": 128, "max_turn_silence": 640},
}


def assemblyai_endpointing_preset(mode: str | None) -> dict[str, int]:
    key = (mode or "default").strip().lower()
    if key not in ASSEMBLYAI_ENDPOINTING_PRESETS:
        # Reuse the common validator's error contract.
        endpointing_ms(mode)
        raise AssertionError("unreachable")
    return dict(ASSEMBLYAI_ENDPOINTING_PRESETS[key])


SONIOX_ENDPOINTING_PRESETS: dict[str, dict[str, float | int]] = {
    "default": {"endpoint_sensitivity": 0.7, "max_endpoint_delay_ms": 1000},
    "accuracy": {"endpoint_sensitivity": 0.55, "max_endpoint_delay_ms": 1500},
    "latency": {"endpoint_sensitivity": 0.85, "max_endpoint_delay_ms": 600},
}


def soniox_endpointing_preset(mode: str | None) -> dict[str, float | int]:
    """Resolve the common endpointing mode to Soniox's sensitivity and max-delay controls."""
    key = (mode or "default").strip().lower()
    if key not in SONIOX_ENDPOINTING_PRESETS:
        raise ValueError(
            f"unknown stt_endpointing_mode {mode!r}; "
            f"expected one of {sorted(SONIOX_ENDPOINTING_PRESETS)}"
        )
    return dict(SONIOX_ENDPOINTING_PRESETS[key])


#: A deliberately short, English-only list. Deepgram's medical models boost these without extra
#: configuration; for `keyterm` prompting we send them explicitly. Anything longer starts to
#: bias the decoder towards medical words in ordinary conversation, which is the failure mode
#: customers actually complain about ("it thought I said hypertension when I said tension").
MEDICAL_VOCABULARY_EN: tuple[str, ...] = (
    "metformin",
    "atorvastatin",
    "lisinopril",
    "levothyroxine",
    "albuterol",
    "omeprazole",
    "metoprolol",
    "gabapentin",
    "acetaminophen",
    "ibuprofen",
    "hypertension",
    "hypotension",
    "tachycardia",
    "bradycardia",
    "myocardial infarction",
    "pulmonary embolism",
    "deep vein thrombosis",
    "HbA1c",
    "creatinine",
    "milligrams",
    "milliliters",
    "subcutaneous",
    "intramuscular",
    "pro re nata",
)


def medical_vocabulary(
    enabled: bool,
    *,
    language: str = "en-US",
    extra_terms: Sequence[str] | None = None,
) -> list[str]:
    """Return the boosted-term list for a medical deployment, or `[]` when disabled.

    English only: the same word can be an ordinary word in another language, and boosting it there
    costs accuracy on normal conversation with nothing to show for it.
    """
    if not enabled:
        return []
    if not str(language).lower().startswith("en"):
        return []
    terms = list(MEDICAL_VOCABULARY_EN)
    for term in extra_terms or ():
        cleaned = str(term).strip()
        if cleaned and cleaned not in terms:
            terms.append(cleaned)
    return terms


SONIOX_WS_URL = "wss://stt-rt.soniox.com/transcribe-websocket"


@dataclass(frozen=True)
class SonioxSessionConfig:
    """The first WebSocket message Soniox expects, built from our own settings.

    Kept as data so the request shape can be asserted in a test without a socket. Soniox reports
    tokens with `is_final` and closes an utterance with an explicit `<end>` token; both are handled
    in :class:`SonioxSTTProvider` rather than guessed at.
    """

    model: str = "stt-rt-v6"
    sample_rate: int = 8000
    encoding: str = "pcm_s16le"
    language_hints: tuple[str, ...] = ("en",)
    enable_endpoint_detection: bool = True
    endpoint_sensitivity: float = 0.7
    max_endpoint_delay_ms: int = 1000
    client_reference_id: str = ""
    terms: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        if not (-1.0 <= self.endpoint_sensitivity <= 1.0):
            raise ValueError("endpoint_sensitivity must be between -1 and 1")
        if self.sample_rate not in (8000, 16000):
            raise ValueError("Soniox real-time accepts 8000 or 16000 Hz")

    def to_wire(self, *, api_key: str | None = None) -> dict[str, Any]:
        if api_key is not None:
            raise ValueError(
                "Soniox API keys belong in the connection Authorization header, "
                "not the start message"
            )
        payload: dict[str, Any] = {
            "model": self.model,
            "audio_format": self.encoding,
            "sample_rate": self.sample_rate,
            "num_channels": 1,
            "enable_endpoint_detection": self.enable_endpoint_detection,
            "endpoint_sensitivity": self.endpoint_sensitivity,
            "max_endpoint_delay_ms": self.max_endpoint_delay_ms,
            "language_hints": list(self.language_hints),
        }
        if self.client_reference_id:
            payload["client_reference_id"] = self.client_reference_id
        if self.terms:
            payload["context"] = {"terms": list(self.terms)}
        return payload


class SonioxSTTProvider(FrameProcessor):
    """A Soniox real-time STT processor driven through an injected transport.

    The transport is injected (`send` / `recv`) instead of opened here for two reasons: the request
    shape and the transcript assembly are then testable without a socket, and a reconnect policy
    belongs to the pipeline, not to a leaf provider.
    """

    def __init__(
        self,
        *,
        api_key: str,
        config: SonioxSessionConfig | None = None,
        send: Callable[[str], Any] | None = None,
        on_transcript: Callable[[str, bool], Any] | None = None,
        authenticated_transport: bool = False,
    ) -> None:
        super().__init__()
        self._api_key = api_key
        self.config = config or SonioxSessionConfig()
        self._send = send
        self._on_transcript = on_transcript
        # This helper never opens a socket itself.  Require the caller to state
        # that its injected transport performs Bearer authentication; otherwise
        # removing the start-message key would silently create an unauthenticated
        # stream.
        self._authenticated_transport = bool(authenticated_transport)
        self.opened = False
        self.final_transcripts: list[str] = []
        self.utterances = 0

    @property
    def provider(self) -> str:
        return "soniox"

    def open_message(self) -> str:
        if not self._api_key:
            raise ValueError("soniox requires an API key")
        if not self._authenticated_transport:
            raise ValueError(
                "SonioxSTTProvider requires an authenticated injected transport "
                "for Bearer connection authentication"
            )
        self.opened = True
        return json.dumps(self.config.to_wire(), separators=(",", ":"))

    async def push_audio(self, chunk: bytes) -> None:
        """Send audio, opening the session first so the service never sees a bare frame."""
        if self._send is None:
            raise RuntimeError("SonioxSTTProvider needs a `send` transport to push audio")
        if not self.opened:
            await self._send(self.open_message())
        await self._send(base64.b64encode(chunk).decode("ascii"))

    def handle_message(self, raw: str | bytes | dict[str, Any]) -> str:
        """Fold a Soniox event into transcript text and return what became final this time.

        Final tokens are concatenated until the `<end>` marker, which closes the utterance; that is
        the point at which a `TranscriptionFrame` should be emitted downstream. Returning the final
        text (rather than pushing frames) keeps this function synchronous and testable.
        """
        data = json.loads(raw) if isinstance(raw, (str, bytes)) else dict(raw)
        tokens = data.get("tokens") or []
        finals: list[str] = []
        ended = False
        for token in tokens:
            text = str(token.get("text", ""))
            if text == "<end>":
                ended = True
                continue
            if token.get("is_final"):
                finals.append(text)
        if not finals and not ended:
            return ""
        text = "".join(finals).strip()
        if text and self._on_transcript is not None:
            self._on_transcript(text, ended)
        if text:
            self.final_transcripts.append(text)
        if ended:
            self.utterances += 1
        return text

