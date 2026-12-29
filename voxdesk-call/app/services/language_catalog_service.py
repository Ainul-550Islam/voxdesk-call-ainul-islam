"""Provider-backed language discovery and fail-closed routing (P31).

The catalog is deliberately built from the language maps shipped by the pinned
Pipecat providers, plus the small provider-owned lists that Pipecat passes
through unchanged (Deepgram, Soniox and AssemblyAI).  It does not call a vendor
API to discover languages: a settings page must work without credentials and
must not mistake configuration for connectivity.  The map reader uses AST only;
it does not import a provider SDK while serving the catalog.

A language is reported at its base-language level, not once per regional
variant.  ``supported`` means that at least one STT *and* one TTS catalog entry
exist.  ``routeable`` additionally requires implemented, configured and
selectable providers.  ``tested`` is changed only by an actual round-trip
result; it is never inferred from a successful constructor or catalog read.
"""
from __future__ import annotations

import ast
from dataclasses import dataclass
from importlib import metadata
from functools import lru_cache
from pathlib import Path
from typing import Any, Iterable, Mapping

from pipecat.transcriptions.language import Language

from app.agent.errors import UnsupportedProviderFeatureError
from app.core.safety_phrases import (
    LanguageNotReadyError,
    get_safety_phrases,
    is_language_ready,
    require_language_ready,
)


# Pipecat's enum contains aliases as well as languages.  Merge the aliases that
# denote the same language for the distinct-language count; retain the original
# locale in each capability so a regional request can still use its exact map.
_BASE_ALIASES = {"cmn": "zh", "jw": "jv", "tl": "fil"}

# These lists are provider documentation lists, intersected with the Pipecat
# enum below.  Keeping them explicit is safer than treating Pipecat's fallback
# ``resolve_language`` behavior as proof of support.
_DEEPGRAM_STT_BASES = frozenset({
    "af", "ar", "be", "bn", "bs", "bg", "ca", "zh", "hr", "cs", "da",
    "nl", "en", "et", "fi", "fr", "gl", "de", "el", "gu", "he", "hi",
    "hu", "id", "it", "ja", "kn", "ko", "lv", "lt", "mk", "ms", "mr",
    "no", "fa", "pl", "pt", "ro", "ru", "sr", "sk", "sl", "es", "sv",
    "tl", "ta", "te", "th", "tr", "uk", "vi", "xh", "zu",
})
_SONIOX_STT_BASES = frozenset({
    "af", "sq", "ar", "az", "eu", "be", "bn", "bs", "bg", "ca", "zh",
    "hr", "cs", "da", "nl", "en", "et", "fi", "fr", "gl", "de", "el",
    "gu", "he", "hi", "hu", "is", "id", "it", "ja", "kn", "kk", "ko",
    "lv", "lt", "mk", "ms", "ml", "mr", "no", "fa", "pl", "pt", "pa",
    "ro", "ru", "sr", "sk", "sl", "es", "su", "sw", "sv", "tl", "ta",
    "te", "th", "tr", "uk", "ur", "uz", "vi", "cy",
})

# module, function, source description.  Azure STT and TTS intentionally share
# the provider's common map; Google and ElevenLabs have separate STT/TTS maps.
_PIPECAT_MAP_SOURCES: dict[tuple[str, str], tuple[str, str, str]] = {
    ("stt", "azure"): (
        "pipecat/services/azure/common.py", "language_to_azure_language",
        "Pipecat Azure Speech language map",
    ),
    ("tts", "azure"): (
        "pipecat/services/azure/common.py", "language_to_azure_language",
        "Pipecat Azure Speech language map",
    ),
    ("stt", "openai_whisper"): (
        "pipecat/services/whisper/base_stt.py", "language_to_whisper_language",
        "Pipecat Whisper API language map",
    ),
    ("stt", "google"): (
        "pipecat/services/google/stt.py", "language_to_google_stt_language",
        "Pipecat Google Speech-to-Text language map",
    ),
    ("tts", "google"): (
        "pipecat/services/google/tts.py", "language_to_google_tts_language",
        "Pipecat Google Text-to-Speech language map",
    ),
    ("stt", "elevenlabs"): (
        "pipecat/services/elevenlabs/stt.py", "language_to_elevenlabs_language",
        "Pipecat ElevenLabs STT language map",
    ),
    ("tts", "elevenlabs"): (
        "pipecat/services/elevenlabs/tts.py", "language_to_elevenlabs_language",
        "Pipecat ElevenLabs TTS language map",
    ),
    ("tts", "cartesia"): (
        "pipecat/services/cartesia/tts.py", "language_to_cartesia_language",
        "Pipecat Cartesia language map",
    ),
    # MiniMax's map contains provider language names rather than ISO codes;
    # those names are retained verbatim because that is what its adapter sends.
    ("tts", "minimax"): (
        "pipecat/services/minimax/tts.py", "language_to_minimax_language",
        "Pipecat MiniMax language map",
    ),
}

_EXPLICIT_SOURCES = {
    ("stt", "deepgram"): (
        _DEEPGRAM_STT_BASES,
        "Deepgram Models & Languages overview (provider documentation)",
    ),
    ("stt", "soniox"): (
        _SONIOX_STT_BASES,
        "Soniox supported languages (provider documentation)",
    ),
    # These configured model families are explicitly English-only in the
    # registry.  Listing only English is conservative; it never claims an
    # unverified multilingual capability.
    ("tts", "deepgram"): (frozenset({"en"}), "Deepgram Aura English model names"),
    ("tts", "openai"): (frozenset({"en"}), "OpenAI TTS English voice/model baseline"),
    ("tts", "fish_audio"): (frozenset({"en"}), "Fish Audio English baseline"),
}


class LanguageRoutingError(UnsupportedProviderFeatureError, ValueError):
    """A requested language cannot be routed without guessing.

    It remains a ``ValueError`` for catalog/API callers and an
    ``UnsupportedProviderFeatureError`` for existing speech-builder callers.
    """

    def __init__(
        self,
        code: str,
        *,
        category: str | None = None,
        provider: str | None = None,
        missing_stt: bool = False,
        missing_tts: bool = False,
        message: str | None = None,
    ) -> None:
        self.code = code
        self.category = category
        self.provider = provider
        self.missing_stt = missing_stt
        self.missing_tts = missing_tts
        if message is None:
            missing = []
            if missing_stt:
                missing.append("STT")
            if missing_tts:
                missing.append("TTS")
            detail = f" ({', '.join(missing)} unavailable)" if missing else ""
            message = f"Language {code!r} is not supported by the requested provider route{detail}"
        super().__init__(message, provider=provider or "unknown")


@dataclass(frozen=True)
class ProviderLanguage:
    """One provider's own code for one base language."""

    category: str
    provider: str
    language: str
    locale: str
    provider_code: str
    source: str

    def as_dict(self) -> dict[str, Any]:
        return {
            "category": self.category,
            "provider": self.provider,
            "language": self.language,
            "locale": self.locale,
            "provider_code": self.provider_code,
            "source": self.source,
        }


@dataclass(frozen=True)
class _CatalogSnapshot:
    capabilities: tuple[ProviderLanguage, ...]
    providers: tuple[dict[str, Any], ...]


def _base_codes() -> frozenset[str]:
    return frozenset(value.value.split("-", 1)[0].casefold() for value in Language)


def _normalize_base(code: str) -> str:
    base = str(code or "").strip().replace("_", "-").split("-", 1)[0].casefold()
    return _BASE_ALIASES.get(base, base)


def _canonical_locale(value: str) -> str:
    """Return Pipecat's spelling for a known enum value, case-insensitively."""
    raw = str(value or "").strip().replace("_", "-")
    if not raw:
        raise LanguageRoutingError(str(value or ""))
    for item in Language:
        if item.value.casefold() == raw.casefold():
            return item.value
    # Some Pipecat maps contain a base language only through regional enum
    # members (for example iu-Cans).  Accept that known base internally, but
    # never turn an arbitrary unrecognized regional code into a supported one.
    if "-" not in raw:
        for item in Language:
            if item.value.split("-", 1)[0].casefold() == raw.casefold():
                return item.value
    raise LanguageRoutingError(str(value or ""), message=f"Unknown language code {value!r}")


def _locale_base(locale: str) -> str:
    return _normalize_base(_canonical_locale(locale).split("-", 1)[0])


def _pipecat_distribution_path(relative: str) -> Path | None:
    try:
        distribution = metadata.distribution("pipecat-ai")
        return Path(distribution.locate_file(relative))
    except (metadata.PackageNotFoundError, OSError, TypeError):
        return None


def _extract_pipecat_map(relative: str, function_name: str) -> tuple[ProviderLanguage, ...]:
    """Read a provider map without importing its SDK or executing fallback code.

    Pipecat 0.0.94 keeps these maps inside mapper functions.  Reading the
    pinned source is intentional: calling the mapper would silently substitute
    a base code for an unsupported language, which is exactly what P31 must
    not do.  If source distributions are omitted from a deployment, the
    provider is reported as not catalogued rather than guessed.
    """
    path = _pipecat_distribution_path(relative)
    if path is None or not path.is_file():
        return ()
    try:
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    except (OSError, SyntaxError, UnicodeError):
        return ()
    function = next(
        (
            node for node in tree.body
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
            and node.name == function_name
        ),
        None,
    )
    if function is None:
        return ()
    entries: list[ProviderLanguage] = []
    for node in ast.walk(function):
        if not isinstance(node, ast.Assign):
            continue
        if not any(isinstance(target, ast.Name) and target.id == "LANGUAGE_MAP" for target in node.targets):
            continue
        if not isinstance(node.value, ast.Dict):
            continue
        for key, value in zip(node.value.keys, node.value.values):
            if not (
                isinstance(key, ast.Attribute)
                and isinstance(key.value, ast.Name)
                and key.value.id == "Language"
                and isinstance(value, ast.Constant)
                and isinstance(value.value, str)
                and value.value.strip()
            ):
                continue
            try:
                locale = Language[key.attr].value
            except KeyError:
                continue
            original_base = locale.split("-", 1)[0].casefold()
            language = _BASE_ALIASES.get(original_base, original_base)
            entries.append(
                ProviderLanguage(
                    category="",
                    provider="",
                    language=language,
                    locale=locale,
                    provider_code=value.value.strip(),
                    source=f"{relative}::{function_name}",
                )
            )
    return tuple(entries)


def _with_identity(
    category: str,
    provider: str,
    entries: Iterable[ProviderLanguage],
    source: str,
) -> tuple[ProviderLanguage, ...]:
    result: list[ProviderLanguage] = []
    seen: set[tuple[str, str, str]] = set()
    known_bases = _base_codes()
    for entry in entries:
        # Validate the original Pipecat locale before merging aliases.  This
        # keeps documented provider codes out when the pinned enum does not
        # know them, without rejecting a normalized alias such as tl -> fil.
        original_base = entry.locale.split("-", 1)[0].casefold()
        if original_base not in known_bases:
            continue
        language = entry.language
        item = ProviderLanguage(
            category=category,
            provider=provider,
            language=language,
            locale=entry.locale,
            provider_code=entry.provider_code,
            source=source or entry.source,
        )
        identity = (item.language, item.locale, item.provider_code)
        if identity not in seen:
            seen.add(identity)
            result.append(item)
    return tuple(result)


@lru_cache(maxsize=None)
def _capabilities(category: str, provider: str) -> tuple[ProviderLanguage, ...]:
    if (category, provider) == ("stt", "assemblyai"):
        from app.agent.providers.assemblyai_common import ASSEMBLYAI_SUPPORTED_LANGUAGE_CODES

        entries = [
            ProviderLanguage("stt", "assemblyai", _normalize_base(code), code, code, "AssemblyAI adapter language list")
            for code in sorted(ASSEMBLYAI_SUPPORTED_LANGUAGE_CODES)
        ]
        return _with_identity("stt", "assemblyai", entries, "AssemblyAI adapter language list")
    explicit = _EXPLICIT_SOURCES.get((category, provider))
    if explicit is not None:
        codes, source = explicit
        entries = [
            ProviderLanguage(category, provider, _normalize_base(code), code, code, source)
            for code in sorted(codes)
        ]
        return _with_identity(category, provider, entries, source)
    source_info = _PIPECAT_MAP_SOURCES.get((category, provider))
    if source_info is None:
        return ()
    relative, function_name, description = source_info
    entries = _extract_pipecat_map(relative, function_name)
    return _with_identity(category, provider, entries, description)


def provider_language_codes(category: str, provider: str) -> tuple[str, ...]:
    """Base languages explicitly catalogued for one provider/category."""
    return tuple(sorted({item.language for item in _capabilities(category, provider)}))


def _provider_specs() -> list[tuple[str, Any]]:
    # Imported lazily to keep this module usable by the registry's own catalog
    # serializer without a module-import cycle.
    from app.agent.providers.registry import STT_PROVIDER_CATALOG, TTS_PROVIDER_CATALOG

    return [("stt", spec) for spec in STT_PROVIDER_CATALOG.values()] + [
        ("tts", spec) for spec in TTS_PROVIDER_CATALOG.values()
    ]


def _provider_status(category: str, provider: str) -> dict[str, Any]:
    from app.agent.providers.registry import (
        is_provider_configured,
        missing_provider_distributions,
        missing_provider_env,
        resolve_provider_spec,
    )

    try:
        spec = resolve_provider_spec(category, provider)
    except ValueError:
        return {
            "category": category,
            "provider": provider,
            "configured": False,
            "installed": False,
            "selectable": False,
            "implemented": False,
            "supported_languages": [],
            "language_status": "not_catalogued",
            "reason": "unknown provider",
        }
    missing_env = missing_provider_env(category, provider)
    missing_distributions = missing_provider_distributions(spec)
    configured = bool(spec.implemented and not missing_env and not missing_distributions)
    selectable = bool(configured and spec.selectable)
    codes = provider_language_codes(category, provider)
    reason = None
    if not spec.implemented:
        reason = "provider is not implemented/selectable"
    elif not spec.selectable:
        reason = "provider is disabled in this runtime"
    elif missing_distributions:
        reason = f"missing Python distribution(s): {', '.join(missing_distributions)}"
    elif missing_env:
        reason = f"missing environment variable(s): {', '.join(missing_env)}"
    return {
        "category": category,
        "provider": provider,
        "display_name": spec.display_name,
        "default_model": spec.default_model,
        "configured": configured,
        "installed": not missing_distributions,
        "selectable": selectable,
        "implemented": spec.implemented,
        "supported_languages": list(codes),
        "language_status": "catalogued" if codes else "not_catalogued",
        "reachable": "not_checked",
        "authenticated": "not_checked",
        "runtime_probe": "not_performed",
        "reason": reason,
    }


def _all_provider_statuses() -> tuple[dict[str, Any], ...]:
    return tuple(_provider_status(category, spec.provider) for category, spec in _provider_specs())


@lru_cache(maxsize=1)
def _catalog_snapshot() -> _CatalogSnapshot:
    capabilities: list[ProviderLanguage] = []
    for category, spec in _provider_specs():
        capabilities.extend(_capabilities(category, spec.provider))
    return _CatalogSnapshot(capabilities=tuple(capabilities), providers=_all_provider_statuses())


def clear_language_catalog_cache() -> None:
    _capabilities.cache_clear()
    _catalog_snapshot.cache_clear()


def canonical_language_code(code: str) -> str:
    """Return a known base language, refusing unknown/regional inventions."""
    locale = _canonical_locale(code)
    return _locale_base(locale)


def canonical_locale_code(code: str) -> str:
    """Return Pipecat's exact spelling for a known base or regional code."""
    return _canonical_locale(code)


def _capabilities_for_language(language: str) -> list[ProviderLanguage]:
    return [item for item in _catalog_snapshot().capabilities if item.language == language]


def _status_map() -> dict[tuple[str, str], dict[str, Any]]:
    return {(item["category"], item["provider"]): item for item in _catalog_snapshot().providers}


def _best_capability(
    capabilities: list[ProviderLanguage],
    requested_locale: str,
) -> ProviderLanguage:
    """Choose an exact provider map entry, then an explicit base entry."""
    if not capabilities:
        raise LanguageRoutingError(requested_locale)
    locale = _canonical_locale(requested_locale)
    exact = [item for item in capabilities if item.locale.casefold() == locale.casefold()]
    if exact:
        return sorted(exact, key=lambda item: (item.provider, item.provider_code))[0]
    base = locale.split("-", 1)[0].casefold()
    base_matches = [
        item for item in capabilities
        if item.locale.split("-", 1)[0].casefold() == base
        or _normalize_base(item.locale) == _normalize_base(base)
    ]
    if base_matches:
        # Prefer a base-code entry over an arbitrary regional entry.
        return sorted(base_matches, key=lambda item: ("-" in item.locale, item.provider, item.provider_code))[0]
    # A provider may map several Pipecat regional locales to one base language
    # (notably ElevenLabs).  Any of those entries is a real provider mapping;
    # use the deterministic first one rather than inventing a regional code.
    return sorted(capabilities, key=lambda item: (item.provider, item.locale, item.provider_code))[0]


def _provider_entry(
    item: ProviderLanguage,
    requested_locale: str,
    statuses: Mapping[tuple[str, str], dict[str, Any]],
) -> dict[str, Any]:
    selected = _best_capability([item], requested_locale)
    # _best_capability on a singleton can select a different locale only when
    # no exact/base match exists; that is still a catalogued mapping, not a
    # newly invented code.
    status = statuses.get((item.category, item.provider), {})
    return {
        **selected.as_dict(),
        "configured": bool(status.get("configured", False)),
        "selectable": bool(status.get("selectable", False)),
        "implemented": bool(status.get("implemented", False)),
        "default_model": status.get("default_model"),
        "reason": status.get("reason"),
        "tested": bool(_TEST_RESULTS.get(selected.language, {}).get("passed") is not None),
        "roundtrip_passed": _TEST_RESULTS.get(selected.language, {}).get("passed"),
    }


def _language_row(language: str, requested_locale: str | None = None) -> dict[str, Any]:
    capabilities = _capabilities_for_language(language)
    statuses = _status_map()
    requested = _canonical_locale(requested_locale or language)
    def collapse(category: str) -> list[dict[str, Any]]:
        raw = [item for item in capabilities if item.category == category]
        collapsed: list[dict[str, Any]] = []
        for provider in sorted({item.provider for item in raw}):
            group = [item for item in raw if item.provider == provider]
            selected = _best_capability(group, requested)
            collapsed.append(_provider_entry(selected, requested, statuses))
        return collapsed

    # Collapse multiple regional map entries for the same provider to the best
    # one, while retaining all variants in the catalog metadata.
    stt = collapse("stt")
    tts = collapse("tts")
    available_stt = [item for item in stt if item["selectable"]]
    available_tts = [item for item in tts if item["selectable"]]
    supported = bool(stt and tts)
    routeable = bool(available_stt and available_tts)
    ready = is_language_ready(language)
    safety = get_safety_phrases(language).as_dict() if ready else None
    result = _TEST_RESULTS.get(language, {})
    missing: list[str] = []
    if not stt:
        missing.append("stt")
    if not tts:
        missing.append("tts")
    if stt and not available_stt:
        missing.append("configured_stt")
    if tts and not available_tts:
        missing.append("configured_tts")
    if not ready:
        missing.append("safety_phrases")
    variants = sorted({item.locale for item in capabilities} | {requested})
    return {
        "code": language,
        "requested_code": requested,
        "label": _LANGUAGE_LABELS.get(language, language),
        "native": _LANGUAGE_LABELS.get(language, language),
        "variants": variants,
        "supported": supported,
        "routeable": routeable,
        "enableable": bool(routeable and ready),
        "tested": bool(result),
        "status": "tested" if result else "untested",
        "roundtrip_passed": result.get("passed"),
        "stt": stt,
        "tts": tts,
        "stt_providers": [item["provider"] for item in stt],
        "tts_providers": [item["provider"] for item in tts],
        "available_stt_providers": [item["provider"] for item in available_stt],
        "available_tts_providers": [item["provider"] for item in available_tts],
        "safety_ready": ready,
        "safety": safety,
        "sample_sentence": safety.get("sample_sentence") if safety else None,
        "missing": missing,
        "provider_status": [statuses[key] for key in sorted(statuses)],
    }


_LANGUAGE_LABELS = {
    "af": "Afrikaans", "am": "Amharic", "ar": "Arabic", "as": "Assamese",
    "ast": "Asturian", "az": "Azerbaijani", "be": "Belarusian", "bg": "Bulgarian",
    "bn": "Bengali", "bs": "Bosnian", "ca": "Catalan", "ceb": "Cebuano",
    "cs": "Czech", "cy": "Welsh", "da": "Danish", "de": "German", "el": "Greek",
    "en": "English", "es": "Spanish", "et": "Estonian", "eu": "Basque",
    "fa": "Persian", "ff": "Fulah", "fi": "Finnish", "fil": "Filipino",
    "fr": "French", "ga": "Irish", "gl": "Galician", "gu": "Gujarati",
    "ha": "Hausa", "he": "Hebrew", "hi": "Hindi", "hr": "Croatian",
    "hu": "Hungarian", "hy": "Armenian", "id": "Indonesian", "ig": "Igbo",
    "is": "Icelandic", "it": "Italian", "iu": "Inuktitut", "ja": "Japanese",
    "jv": "Javanese", "ka": "Georgian", "kea": "Kabuverdianu", "kk": "Kazakh",
    "km": "Khmer", "kn": "Kannada", "ko": "Korean", "ku": "Kurdish",
    "ky": "Kyrgyz", "lb": "Luxembourgish", "lg": "Luganda", "ln": "Lingala",
    "lo": "Lao", "lt": "Lithuanian", "luo": "Luo", "lv": "Latvian",
    "mi": "Maori", "mk": "Macedonian", "ml": "Malayalam", "mn": "Mongolian",
    "mr": "Marathi", "ms": "Malay", "mt": "Maltese", "my": "Burmese",
    "nb": "Norwegian Bokmal", "ne": "Nepali", "nl": "Dutch", "nn": "Norwegian Nynorsk",
    "no": "Norwegian", "nso": "Northern Sotho", "ny": "Chichewa", "oc": "Occitan",
    "or": "Odia", "pa": "Punjabi", "pl": "Polish", "ps": "Pashto", "pt": "Portuguese",
    "ro": "Romanian", "ru": "Russian", "sd": "Sindhi", "si": "Sinhala",
    "sk": "Slovak", "sl": "Slovenian", "sn": "Shona", "so": "Somali",
    "sq": "Albanian", "sr": "Serbian", "su": "Sundanese", "sv": "Swedish",
    "sw": "Swahili", "ta": "Tamil", "te": "Telugu", "tg": "Tajik", "th": "Thai",
    "tl": "Tagalog", "tr": "Turkish", "uk": "Ukrainian", "umb": "Umbundu",
    "ur": "Urdu", "uz": "Uzbek", "vi": "Vietnamese", "wo": "Wolof",
    "wuu": "Wu Chinese", "xh": "Xhosa", "yue": "Cantonese", "zh": "Chinese",
    "zu": "Zulu",
}


def language_catalog(*, refresh: bool = False) -> dict[str, Any]:
    """Return the distinct-language catalog and honest provider status."""
    if refresh:
        clear_language_catalog_cache()
    snapshot = _catalog_snapshot()
    languages = sorted({item.language for item in snapshot.capabilities})
    rows = [_language_row(language) for language in languages]
    routeable_count = sum(1 for row in rows if row["routeable"])
    return {
        "languages": rows,
        "count": len(rows),
        "distinct_language_count": len(rows),
        "routeable_count": routeable_count,
        "tested_count": sum(1 for row in rows if row["tested"]),
        "providers": list(snapshot.providers),
        "source": "pinned Pipecat provider language maps and provider-owned documentation lists",
        "live_probe": "not_performed",
        "note": "Catalog support is not live-provider verification. Tested means a round-trip result was recorded in this process.",
    }


def get_language_status(code: str) -> dict[str, Any]:
    language = canonical_language_code(code)
    row = _language_row(language, code)
    return row


def require_provider_language(category: str, provider: str, code: str) -> ProviderLanguage:
    """Validate one explicit provider before its builder/credentials are used."""
    language = canonical_language_code(code)
    capabilities = [
        item for item in _capabilities(category, provider)
        if item.language == language
    ]
    if not capabilities:
        raise LanguageRoutingError(
            code,
            category=category,
            provider=provider,
            message=f"{provider} {category.upper()} does not support {code!r}",
        )
    requested = _canonical_locale(code)
    return _best_capability(capabilities, requested)


def route_for_language(code: str, *, require_configured: bool = False) -> dict[str, Any]:
    """Return STT/TTS candidates, refusing when either side is absent."""
    language = canonical_language_code(code)
    row = _language_row(language, code)
    if not row["stt"] or not row["tts"]:
        raise LanguageRoutingError(
            code,
            missing_stt=not row["stt"],
            missing_tts=not row["tts"],
            message=f"No complete STT/TTS route for {code!r}",
        )
    if require_configured:
        if not row["available_stt_providers"] or not row["available_tts_providers"]:
            raise LanguageRoutingError(
                code,
                message=f"No configured/selectable STT and TTS route for {code!r}: {row['missing']}",
            )
    return {
        "language": language,
        "requested_code": row["requested_code"],
        "stt": row["stt"],
        "tts": row["tts"],
        "available_stt": [item for item in row["stt"] if item["selectable"]],
        "available_tts": [item for item in row["tts"] if item["selectable"]],
        "stt_provider": row["available_stt_providers"][0] if row["available_stt_providers"] else row["stt_providers"][0],
        "tts_provider": row["available_tts_providers"][0] if row["available_tts_providers"] else row["tts_providers"][0],
        "supported": True,
        "routeable": bool(row["available_stt_providers"] and row["available_tts_providers"]),
    }


def require_language_enableable(code: str) -> dict[str, Any]:
    """P32 gate: safety copy first, then a configured STT/TTS route."""
    try:
        safety = require_language_ready(code)
    except LanguageNotReadyError as exc:
        raise LanguageRoutingError(
            code,
            message=f"Language {code!r} cannot be enabled: missing required safety phrases ({', '.join(exc.missing)})",
        ) from exc
    route = route_for_language(code, require_configured=True)
    return {**route, "safety": safety.as_dict(), "enableable": True}


# Process-local round-trip observations.  They are intentionally not represented
# as durable or live verification after a restart.
_TEST_RESULTS: dict[str, dict[str, Any]] = {}


def record_roundtrip_result(code: str, result: Mapping[str, Any]) -> None:
    language = canonical_language_code(code)
    _TEST_RESULTS[language] = dict(result)


def clear_roundtrip_results() -> None:
    _TEST_RESULTS.clear()


__all__ = [
    "LanguageRoutingError",
    "ProviderLanguage",
    "canonical_language_code",
    "canonical_locale_code",
    "clear_language_catalog_cache",
    "clear_roundtrip_results",
    "get_language_status",
    "language_catalog",
    "provider_language_codes",
    "record_roundtrip_result",
    "require_language_enableable",
    "require_provider_language",
    "route_for_language",
]
