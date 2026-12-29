"""Language profiles backed by the provider catalog (P31).

The original 13 profiles remain as compatibility aliases for existing tenant
records, but they are no longer the source of provider support.  New base
languages are added from :mod:`app.services.language_catalog_service`; provider
builders validate the requested language against the selected provider before
constructing a client.  ``get_profile`` retains its historical display-only
English fallback for old callers, while ``require_profile`` and all speech
routing paths are strict and refuse unknown codes.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


# Deepgram Nova-3 language coverage is narrower than Nova-2's in the legacy
# configuration.  P31 still validates the actual provider map; the model choice
# below preserves that existing fallback for Bengali.
NOVA3_LANGUAGES = {"en", "es", "fr", "de", "hi", "ru", "pt", "ja", "it", "nl"}
MULTILINGUAL_TTS_MODEL = "eleven_flash_v2_5"
ENGLISH_TTS_MODEL = "eleven_flash_v2"
DEFAULT_LANGUAGE = "en-US"


@dataclass(frozen=True)
class LanguageProfile:
    code: str                 # BCP-47 or a provider-catalog base code
    name: str                 # human label for the dashboard
    native_name: str
    stt_language: str         # provider-neutral display value; routing uses the catalog
    rtl: bool = False
    meridiem: tuple[str, str] = ("A M", "P M")
    currency_word: str = "dollars"
    aliases: list[str] = field(default_factory=list)


# These are compatibility/display profiles, not a 13-language allowlist.
LANGUAGES: dict[str, LanguageProfile] = {
    "en-US": LanguageProfile("en-US", "English (US)", "English", "en-US"),
    "en-GB": LanguageProfile("en-GB", "English (UK)", "English", "en-GB", currency_word="pounds"),
    "en-AU": LanguageProfile("en-AU", "English (Australia)", "English", "en-AU"),
    "es-US": LanguageProfile("es-US", "Spanish (US)", "Español", "es", meridiem=("de la mañana", "de la tarde")),
    "es-MX": LanguageProfile("es-MX", "Spanish (Mexico)", "Español", "es", meridiem=("de la mañana", "de la tarde"), currency_word="pesos"),
    "fr-FR": LanguageProfile("fr-FR", "French", "Français", "fr", meridiem=("du matin", "de l'après-midi"), currency_word="euros"),
    "de-DE": LanguageProfile("de-DE", "German", "Deutsch", "de", meridiem=("Uhr vormittags", "Uhr nachmittags"), currency_word="euros"),
    "pt-BR": LanguageProfile("pt-BR", "Portuguese (Brazil)", "Português", "pt-BR", currency_word="reais"),
    "it-IT": LanguageProfile("it-IT", "Italian", "Italiano", "it", currency_word="euros"),
    "nl-NL": LanguageProfile("nl-NL", "Dutch", "Nederlands", "nl", currency_word="euros"),
    "hi-IN": LanguageProfile("hi-IN", "Hindi", "हिन्दी", "hi", currency_word="rupees"),
    "ar-AE": LanguageProfile("ar-AE", "Arabic", "العربية", "ar", rtl=True, currency_word="dirhams"),
    "bn-BD": LanguageProfile("bn-BD", "Bengali", "বাংলা", "bn", currency_word="taka"),
}

_CATALOG_LOADED = False


def _load_catalog_profiles() -> None:
    """Add provider-catalog base profiles once, without replacing aliases."""
    global _CATALOG_LOADED
    if _CATALOG_LOADED:
        return
    from app.services.language_catalog_service import language_catalog

    for row in language_catalog()["languages"]:
        code = str(row["code"])
        if code not in LANGUAGES:
            label = str(row.get("label") or code)
            LANGUAGES[code] = LanguageProfile(code, label, label, code)
    _CATALOG_LOADED = True


def _normalized(code: str) -> str:
    return str(code or "").strip().replace("_", "-")


def get_profile(code: str | None) -> LanguageProfile:
    """Return a display profile, retaining the legacy fallback for old UI callers.

    Speech routing must use :func:`require_profile` instead; it never falls
    back to English for an unknown or unsupported language.
    """
    _load_catalog_profiles()
    if not code:
        return LANGUAGES[DEFAULT_LANGUAGE]
    raw = _normalized(code)
    for known, profile in LANGUAGES.items():
        if known.casefold() == raw.casefold():
            return profile
    base = raw.split("-", 1)[0].casefold()
    for known, profile in LANGUAGES.items():
        if known.split("-", 1)[0].casefold() == base:
            return profile
    return LANGUAGES[DEFAULT_LANGUAGE]


def require_profile(code: str) -> LanguageProfile:
    """Strict profile lookup used by runtime language resolution."""
    from app.services.language_catalog_service import canonical_language_code

    canonical = canonical_language_code(code)
    _load_catalog_profiles()
    raw = _normalized(code)
    # Preserve an exact legacy/regional profile before falling back to its
    # base-language display profile (en-US must not become generic English).
    for known, profile in LANGUAGES.items():
        if known.casefold() == raw.casefold():
            return profile
    if canonical in LANGUAGES:
        return LANGUAGES[canonical]
    # A known regional code need not have a hand-written profile.  Use its
    # base label while retaining the requested code for provider mapping.
    base = get_profile(canonical)
    return LanguageProfile(canonical, base.name, base.native_name, canonical, rtl=base.rtl)


def is_english(code: str | None) -> bool:
    return get_profile(code).code.split("-", 1)[0].casefold() == "en"


def _provider_code(category: str, provider: str, code: str) -> str:
    from app.services.language_catalog_service import require_provider_language

    return require_provider_language(category, provider, code).provider_code


def deepgram_options(code: str | None, preferred_model: str = "nova-3") -> dict:
    """Return Deepgram options using its catalogued language code.

    Unknown codes and languages Deepgram does not catalog are refused rather
    than silently becoming US English.  The Bengali Nova-2 compatibility
    fallback is retained for existing configurations.
    """
    from app.services.language_catalog_service import canonical_language_code

    raw = str(code or DEFAULT_LANGUAGE)
    canonical = canonical_language_code(raw)
    profile = require_profile(raw)
    language = _provider_code("stt", "deepgram", raw)
    if preferred_model == "nova-3" and canonical == "bn":
        model = "nova-2"
    else:
        model = preferred_model
    return {
        "model": model,
        "language": language,
        "smart_format": True,
        "punctuate": True,
        "filler_words": canonical == "en",
    }


def elevenlabs_options(code: str | None, voice_id: str | None = None) -> dict:
    """Return ElevenLabs model/language options from its TTS catalog."""
    from app.services.language_catalog_service import canonical_language_code

    raw = str(code or DEFAULT_LANGUAGE)
    canonical = canonical_language_code(raw)
    language = _provider_code("tts", "elevenlabs", raw)
    return {
        "model": ENGLISH_TTS_MODEL if canonical == "en" else MULTILINGUAL_TTS_MODEL,
        "language_code": language,
        "voice_id": voice_id,
    }


def llm_language_instruction(code: str | None) -> str:
    """Append a explicit language instruction without changing provider routes."""
    raw = str(code or DEFAULT_LANGUAGE)
    profile = require_profile(raw)
    canonical = profile.code.split("-", 1)[0].casefold()
    if canonical == "en" and profile.code == DEFAULT_LANGUAGE:
        return ""
    if canonical == "en":
        region = "British" if profile.code.casefold() == "en-gb" else "Australian" if profile.code.casefold() == "en-au" else "local"
        return (
            f"\n\nLANGUAGE: Speak {region} English. Use {region} spelling, "
            f"date order (day before month) and local phrasing.\n"
        )
    return (
        f"\n\nLANGUAGE: Speak ONLY {profile.name} ({profile.native_name}). "
        f"Even if the caller uses an English word, keep replying in "
        f"{profile.native_name}. Never apologise for the language.\n"
    )


def supported_languages() -> list[dict]:
    """Return display rows for compatibility aliases plus catalog base languages."""
    _load_catalog_profiles()
    rows: list[dict] = []
    for profile in LANGUAGES.values():
        try:
            model = deepgram_options(profile.code)["model"]
        except ValueError:
            # A language can be catalogued for TTS without Deepgram STT.  It is
            # still visible, but has no Deepgram model claim.
            model = ""
        rows.append({
            "code": profile.code,
            "label": profile.name,
            "native": profile.native_name,
            "rtl": profile.rtl,
            "stt_model": model,
        })
    return rows


__all__ = [
    "DEFAULT_LANGUAGE",
    "LANGUAGES",
    "LanguageProfile",
    "deepgram_options",
    "elevenlabs_options",
    "get_profile",
    "is_english",
    "llm_language_instruction",
    "require_profile",
    "supported_languages",
]
