"""Provider-sourced language catalog and per-language routing (Part 7, P31).

The language list comes from the providers' own documentation, stored in
``app/services/data/provider_languages.json``. Nothing here invents a code: a language
is supported by a provider only when that provider's list names it.

Rules enforced here:

* A language is an *base* language: ``en-US`` and ``en-GB`` are both ``en``. Aliases the
  providers use for the same language (``iw`` for Hebrew, ``cmn`` for Mandarin, ...) are
  folded into one code, so the distinct-language count is not inflated.
* A call is routed only to a provider that lists the language AND is selectable in this
  deployment (configured and installed). If none qualifies, :class:`UnsupportedLanguageError`
  is raised. A language is never sent to a provider that does not list it.
* Each language is ``tested`` only when a live round-trip check has passed for it (see
  ``language_roundtrip_service``). Otherwise it is ``untested``.
"""

from __future__ import annotations

import json
import os
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path
from typing import Callable

DATA_PATH = Path(__file__).resolve().parent / "data" / "provider_languages.json"
ROUNDTRIP_STORE_PATH = Path(
    os.environ.get(
        "LANGUAGE_ROUNDTRIP_STORE",
        str(Path(__file__).resolve().parents[2] / "data" / "language_roundtrip.json"),
    )
)

STATUS_TESTED = "tested"
STATUS_UNTESTED = "untested"

# Preference order when several selectable providers support a language. The first one wins.
STT_PREFERENCE = ("deepgram", "assemblyai", "soniox", "azure", "google", "openai_whisper")
TTS_PREFERENCE = ("elevenlabs", "cartesia", "azure", "google", "deepgram", "openai")

# Right-to-left scripts.
RTL_LANGUAGES = frozenset({"ar", "he", "fa", "ur", "ps", "ckb", "yi", "dv"})


class UnsupportedLanguageError(ValueError):
    """No provider in the catalog supports this language. The call must be refused."""


class NoSelectableProviderError(UnsupportedLanguageError):
    """Providers support this language, but none is configured and installed here."""


@dataclass(frozen=True)
class ProviderLanguages:
    category: str  # "stt" | "tts"
    provider: str
    source: str
    kind: str
    codes: frozenset[str]  # as published (may include regional locales)
    base_codes: frozenset[str]  # reduced to base languages
    codes_derived_from_names: bool = False


@dataclass(frozen=True)
class LanguageRoute:
    code: str
    stt_provider: str
    tts_provider: str
    status: str


@dataclass(frozen=True)
class CatalogData:
    aliases: dict[str, str]
    providers: dict[tuple[str, str], ProviderLanguages] = field(default_factory=dict)


# English names for every base language in the provider lists. A missing name is a test
# failure (see tests/agent/test_language_routing.py), not a silent fallback.
LANGUAGE_NAMES: dict[str, str] = {
    "ab": "Abkhazian", "af": "Afrikaans", "am": "Amharic", "ar": "Arabic", "as": "Assamese",
    "ast": "Asturian", "az": "Azerbaijani", "ba": "Bashkir", "be": "Belarusian", "bg": "Bulgarian",
    "bho": "Bhojpuri", "bn": "Bengali", "bo": "Tibetan", "br": "Breton", "bs": "Bosnian",
    "ca": "Catalan", "ceb": "Cebuano", "ckb": "Central Kurdish", "cs": "Czech", "cy": "Welsh",
    "da": "Danish", "de": "German", "dv": "Dhivehi", "el": "Greek", "en": "English",
    "es": "Spanish", "et": "Estonian", "eu": "Basque", "fa": "Persian", "ff": "Fulah",
    "fi": "Finnish", "fo": "Faroese", "fr": "French", "fy": "Western Frisian", "ga": "Irish",
    "gl": "Galician", "gu": "Gujarati", "ha": "Hausa", "haw": "Hawaiian", "he": "Hebrew",
    "hi": "Hindi", "hr": "Croatian", "ht": "Haitian Creole", "hu": "Hungarian", "hy": "Armenian",
    "id": "Indonesian", "ig": "Igbo", "is": "Icelandic", "it": "Italian", "ja": "Japanese",
    "jv": "Javanese", "ka": "Georgian", "kab": "Kabyle", "kam": "Kamba", "kea": "Kabuverdianu",
    "kk": "Kazakh", "km": "Khmer", "kn": "Kannada", "ko": "Korean", "kok": "Konkani",
    "ky": "Kyrgyz", "la": "Latin", "lb": "Luxembourgish", "lg": "Ganda", "ln": "Lingala",
    "lo": "Lao", "lt": "Lithuanian", "luo": "Luo", "lv": "Latvian", "mg": "Malagasy",
    "mhr": "Eastern Mari", "mi": "Maori", "mk": "Macedonian", "ml": "Malayalam", "mn": "Mongolian",
    "mr": "Marathi", "ms": "Malay", "mt": "Maltese", "my": "Burmese", "ne": "Nepali",
    "nl": "Dutch", "nn": "Norwegian Nynorsk", "no": "Norwegian", "nso": "Northern Sotho",
    "ny": "Nyanja", "oc": "Occitan", "om": "Oromo", "or": "Odia", "pa": "Punjabi", "pl": "Polish",
    "ps": "Pashto", "pt": "Portuguese", "ro": "Romanian", "ru": "Russian", "rup": "Aromanian",
    "sa": "Sanskrit", "sd": "Sindhi", "si": "Sinhala", "sk": "Slovak", "sl": "Slovenian",
    "sn": "Shona", "so": "Somali", "sq": "Albanian", "sr": "Serbian", "su": "Sundanese",
    "sv": "Swedish", "sw": "Swahili", "ta": "Tamil", "te": "Telugu", "tg": "Tajik", "th": "Thai",
    "tk": "Turkmen", "tl": "Tagalog", "tr": "Turkish", "tt": "Tatar", "uk": "Ukrainian",
    "umb": "Umbundu", "ur": "Urdu", "uz": "Uzbek", "vi": "Vietnamese", "wo": "Wolof",
    "wuu": "Wu Chinese", "xh": "Xhosa", "yi": "Yiddish", "yo": "Yoruba", "yue": "Cantonese",
    "zh": "Chinese", "zu": "Zulu",
}


def _base(code: str) -> str:
    """Reduce a provider code or locale to a base language code, without alias folding."""
    return code.strip().replace("_", "-").split("-")[0].lower()


def normalise_language(code: str | None, aliases: dict[str, str] | None = None) -> str:
    """Return the base language code for a BCP-47 tag or provider code.

    Raises ``UnsupportedLanguageError`` for an empty value. It does not check whether the
    code is supported. Use :func:`route_language` for that.
    """
    raw = (code or "").strip()
    if not raw:
        raise UnsupportedLanguageError("language code is empty")
    base = _base(raw)
    table = aliases if aliases is not None else load_catalog().aliases
    return table.get(base, base)


@lru_cache(maxsize=1)
def load_catalog() -> CatalogData:
    raw = json.loads(DATA_PATH.read_text(encoding="utf-8"))
    aliases = {str(k).lower(): str(v).lower() for k, v in raw.get("aliases", {}).items()}
    providers: dict[tuple[str, str], ProviderLanguages] = {}
    for entry in raw["providers"]:
        codes = frozenset(str(c) for c in entry.get("codes", []))
        base = frozenset(normalise_language(c, aliases) for c in codes)
        pl = ProviderLanguages(
            category=entry["category"],
            provider=entry["provider"],
            source=entry["source"],
            kind=entry.get("kind", "codes"),
            codes=codes,
            base_codes=base,
            codes_derived_from_names=bool(entry.get("codes_derived_from_names", False)),
        )
        providers[(pl.category, pl.provider)] = pl
    return CatalogData(aliases=aliases, providers=providers)


def supported_base_languages(category: str | None = None) -> frozenset[str]:
    """Distinct base languages across providers, optionally for one category (stt or tts)."""
    cat = load_catalog()
    out: set[str] = set()
    for (c, _), pl in cat.providers.items():
        if category is None or c == category:
            out |= pl.base_codes
    return frozenset(out)


def providers_listing(code: str, category: str) -> list[str]:
    """Providers in the category whose published list supports ``code``, in preference order."""
    base = normalise_language(code)
    cat = load_catalog()
    pref = STT_PREFERENCE if category == "stt" else TTS_PREFERENCE
    listed = [p for (c, p), pl in cat.providers.items() if c == category and base in pl.base_codes]
    return sorted(listed, key=lambda p: pref.index(p) if p in pref else len(pref))


def _default_selectable(category: str, provider: str) -> bool:
    from app.agent.providers.registry import is_provider_configured

    return is_provider_configured(category, provider)


def route_language(
    code: str,
    *,
    selectable: Callable[[str, str], bool] | None = None,
    results: dict | None = None,
) -> LanguageRoute:
    """Choose the STT and TTS providers for a language, or refuse.

    ``selectable(category, provider)`` decides which providers are usable here. The default
    checks the registry (configured and installed). The result is never a provider that does
    not list the language.
    """
    base = normalise_language(code)
    stt_listed = providers_listing(base, "stt")
    tts_listed = providers_listing(base, "tts")
    if not stt_listed and not tts_listed:
        raise UnsupportedLanguageError(
            f"language {code!r} is not supported by any speech provider in the catalog"
        )
    check = selectable or _default_selectable
    stt = [p for p in stt_listed if _safe_selectable(check, "stt", p)]
    tts = [p for p in tts_listed if _safe_selectable(check, "tts", p)]
    if not stt or not tts:
        missing = "speech-to-text" if not stt else "text-to-speech"
        raise NoSelectableProviderError(
            f"language {base!r} has no configured {missing} provider here "
            f"(listed STT: {stt_listed or 'none'}; listed TTS: {tts_listed or 'none'})"
        )
    return LanguageRoute(
        code=base,
        stt_provider=stt[0],
        tts_provider=tts[0],
        status=language_status(base, results=results),
    )


def _safe_selectable(check: Callable[[str, str], bool], category: str, provider: str) -> bool:
    try:
        return bool(check(category, provider))
    except Exception:  # a broken provider check means "not selectable", never "selectable"
        return False


# ---------------------------------------------------------------- round-trip status store


def load_roundtrip_results(path: Path | None = None) -> dict:
    target = path or ROUNDTRIP_STORE_PATH
    if not target.is_file():
        return {}
    try:
        data = json.loads(target.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def record_roundtrip_result(record: dict, path: Path | None = None) -> None:
    target = path or ROUNDTRIP_STORE_PATH
    results = load_roundtrip_results(target)
    key = f"{record['code']}|{record.get('stt_provider', '')}|{record.get('tts_provider', '')}"
    results[key] = record
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(results, ensure_ascii=False, indent=1), encoding="utf-8")


def language_status(code: str, *, results: dict | None = None) -> str:
    """``tested`` only when a stored round-trip for this language passed."""
    base = normalise_language(code)
    store = results if results is not None else load_roundtrip_results()
    for record in store.values():
        if isinstance(record, dict) and record.get("code") == base and record.get("passed") is True:
            return STATUS_TESTED
    return STATUS_UNTESTED


def language_name(code: str) -> str:
    base = normalise_language(code)
    if base not in LANGUAGE_NAMES:
        raise UnsupportedLanguageError(f"language {code!r} has no catalog name")
    return LANGUAGE_NAMES[base]


def language_entries(
    *,
    query: str = "",
    selectable: Callable[[str, str], bool] | None = None,
    results: dict | None = None,
) -> list[dict]:
    """One row per distinct base language, for the dashboard and the catalog route."""
    store = results if results is not None else load_roundtrip_results()
    check = selectable or _default_selectable
    needle = query.strip().lower()
    rows: list[dict] = []
    for code in sorted(supported_base_languages()):
        name = LANGUAGE_NAMES.get(code, code)
        if needle and needle not in code and needle not in name.lower():
            continue
        stt = providers_listing(code, "stt")
        tts = providers_listing(code, "tts")
        try:
            route = route_language(code, selectable=check, results=store)
            routable = True
            reason = ""
            stt_sel, tts_sel = route.stt_provider, route.tts_provider
        except UnsupportedLanguageError as exc:
            routable = False
            reason = str(exc)
            stt_sel, tts_sel = None, None
        rows.append(
            {
                "code": code,
                "name": name,
                "rtl": code in RTL_LANGUAGES,
                "status": language_status(code, results=store),
                "stt_providers": stt,
                "tts_providers": tts,
                "selected_stt": stt_sel,
                "selected_tts": tts_sel,
                "routable": routable,
                "reason": reason,
            }
        )
    return rows
