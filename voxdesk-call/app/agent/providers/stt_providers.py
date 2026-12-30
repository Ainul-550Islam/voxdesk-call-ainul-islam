"""Multi-provider STT builders with keyword boosting support (Sub-Phase 2C)."""

from __future__ import annotations

from typing import Any, Sequence

from pipecat.processors.frame_processor import FrameProcessor

from app.agent.providers.registry import (
    ProviderNotConfigured,
    check_model_offered,
    get_provider_credential,
    pipecat_language,
    require_provider_configured,
    require_service_account_file,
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


#: Repo model name -> Pipecat's Whisper model enum. Mapped explicitly so no name is guessed.
_WHISPER_MODEL_NAMES = {
    "tiny": "TINY",
    "base": "BASE",
    "small": "SMALL",
    "medium": "MEDIUM",
    "large-v3": "LARGE",
    "large-v3-turbo": "LARGE_V3_TURBO",
}


def _keyword_words(boosted: Sequence[str]) -> list[str]:
    """Strip the ``:boost`` suffix from ``word:boost`` strings, keeping only the words."""
    words: list[str] = []
    for item in boosted:
        word = str(item).rsplit(":", 1)[0].strip()
        if word:
            words.append(word)
    return words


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
    """Build a real Pipecat STT service for the requested provider.

    Every branch returns a Pipecat service class. A provider that is not configured or not
    available raises `ProviderNotConfigured` before any object is created, so nothing is silently
    replaced by a stand-in.
    """
    medical_terms: Sequence[str] | None = None
    if cfg is not None:
        provider = provider or getattr(cfg, "stt_provider", "deepgram")
        model = model or getattr(cfg, "stt_model", None)
        language = (
            getattr(cfg, "stt_language", None) or getattr(cfg, "language", language) or language
        )
        endpointing_mode = endpointing_mode or getattr(cfg, "stt_endpointing_mode", None)
        medical = bool(medical or getattr(cfg, "stt_medical_vocabulary", False))
        medical_terms = getattr(cfg, "stt_medical_terms", None)
        if boosted_keywords is None:
            boosted_keywords = getattr(cfg, "boosted_keywords", None)

    spec = require_provider_configured(
        "stt", provider or "deepgram", configured_settings=configured_settings
    )
    resolved_model = model or spec.default_model
    kw_list = format_boosted_keywords(boosted_keywords)
    endpoint_ms = endpointing_ms(endpointing_mode)
    medical_terms = medical_vocabulary(medical, language=language, extra_terms=medical_terms)

    if spec.provider == "deepgram":
        api_key = get_provider_credential(
            "DEEPGRAM_API_KEY", "deepgram_api_key", configured_settings
        )
        service_class, live_options_class = require_deepgram()
        stt_opts = deepgram_options(language, resolved_model)
        if str(language).strip().lower() in {"multi", "auto", "multilingual"}:
            stt_opts = {
                **stt_opts,
                "model": resolved_model or "nova-3",
                "language": "multi",
                "filler_words": False,
            }
        live_kwargs: dict[str, Any] = {
            # The Twilio and web transports hand STT 8 kHz PCM16 (ulaw_to_pcm runs before STT),
            # so Deepgram must be told linear16, not mulaw.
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
            # nova-3 uses `keyterm` prompting; nova-2 uses `keywords=word:boost`.
            live_kwargs["keyterm"] = medical_terms
        if kw_list:
            live_kwargs["keywords"] = kw_list
        svc = service_class(
            api_key=api_key,
            sample_rate=sample_rate,
            live_options=live_options_class(**live_kwargs),
        )
        setattr(svc, "provider", "deepgram")
        setattr(svc, "keywords", kw_list)
        return svc

    if spec.provider == "assemblyai":
        from pipecat.services.assemblyai.models import AssemblyAIConnectionParams
        from pipecat.services.assemblyai.stt import AssemblyAISTTService

        api_key = get_provider_credential(
            "ASSEMBLYAI_API_KEY", "assemblyai_api_key", configured_settings
        )
        check_model_offered(spec, resolved_model)
        keyterms = list(dict.fromkeys([*_keyword_words(kw_list), *medical_terms]))
        params = AssemblyAIConnectionParams(
            sample_rate=sample_rate,
            encoding="pcm_s16le",
            formatted_finals=True,
            keyterms_prompt=keyterms or None,
        )
        # Pipecat's type only lists the legacy `universal-streaming-*` names; the current v3
        # model IDs are set on the instance, and the URL test pins the value sent on the wire.
        params.speech_model = resolved_model
        svc = AssemblyAISTTService(
            api_key=api_key,
            language=pipecat_language(language),
            connection_params=params,
        )
        setattr(svc, "provider", "assemblyai")
        setattr(svc, "keywords", kw_list)
        return svc

    if spec.provider == "openai_whisper":
        from pipecat.services.openai.stt import OpenAISTTService

        api_key = get_provider_credential("OPENAI_API_KEY", "openai_api_key", configured_settings)
        svc = OpenAISTTService(
            api_key=api_key,
            model=resolved_model,
            language=pipecat_language(language),
            sample_rate=sample_rate,
        )
        setattr(svc, "provider", "openai_whisper")
        return svc

    if spec.provider == "azure":
        from pipecat.services.azure.stt import AzureSTTService

        api_key = get_provider_credential(
            "AZURE_SPEECH_KEY", "azure_speech_key", configured_settings
        )
        region = get_provider_credential(
            "AZURE_SPEECH_REGION", "azure_speech_region", configured_settings
        )
        svc = AzureSTTService(
            api_key=api_key,
            region=region,
            language=pipecat_language(language),
            sample_rate=sample_rate,
        )
        setattr(svc, "provider", "azure")
        return svc

    if spec.provider == "google":
        from pipecat.services.google.stt import GoogleSTTService

        creds_path = get_provider_credential(
            "GOOGLE_APPLICATION_CREDENTIALS", "google_application_credentials", configured_settings
        )
        require_service_account_file(spec, creds_path)
        check_model_offered(spec, resolved_model)
        svc = GoogleSTTService(
            credentials_path=creds_path,
            sample_rate=sample_rate,
            params=GoogleSTTService.InputParams(
                languages=[pipecat_language(language)],
                model=resolved_model,
            ),
        )
        setattr(svc, "provider", "google")
        return svc

    if spec.provider == "soniox":
        from pipecat.services.soniox.stt import SonioxContextObject, SonioxInputParams

        from app.agent.providers.soniox_stt import VoxSonioxSTTService

        api_key = get_provider_credential("SONIOX_API_KEY", "soniox_api_key", configured_settings)
        check_model_offered(spec, resolved_model)
        preset = soniox_endpointing_preset(endpointing_mode)  # rejects an unknown mode name
        allowed = getattr(cfg, "allowed_languages", ()) if cfg is not None else ()
        codes = [
            str(code).strip()
            for code in allowed
            if str(code).strip().lower() not in {"multi", "auto", "multilingual"}
        ] or [language]
        hints = [pipecat_language(code) for code in dict.fromkeys(codes)]
        terms = list(dict.fromkeys([*medical_terms, *_keyword_words(kw_list)]))
        params = SonioxInputParams(
            model=resolved_model,
            audio_format="pcm_s16le",
            num_channels=1,
            language_hints=hints,
            context=SonioxContextObject(terms=terms) if terms else None,
        )
        svc = VoxSonioxSTTService(
            api_key=api_key,
            endpoint_sensitivity=preset["endpoint_sensitivity"],
            max_endpoint_delay_ms=preset["max_endpoint_delay_ms"],
            sample_rate=sample_rate,
            params=params,
        )
        setattr(svc, "provider", "soniox")
        return svc

    if spec.provider == "whisper_local":
        from pipecat.services.whisper import stt as whisper_stt

        check_model_offered(spec, resolved_model)
        model_enum = getattr(whisper_stt.Model, _WHISPER_MODEL_NAMES[resolved_model])
        svc = whisper_stt.WhisperSTTService(
            model=model_enum,
            device="auto",
            compute_type="default",
            language=pipecat_language(language),
            sample_rate=sample_rate,
        )
        setattr(svc, "provider", "whisper_local")
        return svc

    raise ProviderNotConfigured(
        f"no STT builder for provider {spec.provider!r}",
        provider=spec.provider,
        category=spec.category,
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
