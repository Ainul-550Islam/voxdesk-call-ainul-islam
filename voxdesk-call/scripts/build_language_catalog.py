#!/usr/bin/env python3
# File: scripts/build_language_catalog.py — L1: build the locale catalogue from provider facts
"""Generate `app/core/languages.json` instead of hand-editing it.

Why this exists
---------------
`app/core/languages.json` used to be written by hand while claiming
``"generated_by": "scripts/build_language_catalog.py --write"`` — a file that
did not exist. Hand-editing is how a catalogue drifts away from the vendor
tables it cites, and it is how the old ``nova-2: ["*"]`` entry survived long
enough to make a Bengali call look like it had a fallback.

The catalogue is a *merge* of two halves that must not be confused with each
other:

* ``scripts/data/provider_languages.json`` — **provider facts**: the language
  codes each model documents, transcribed from the vendor's own table, each with
  a source URL and a retrieval date. A code that is not there is *unknown*.
* ``scripts/data/locale_catalog.json`` — **product decisions**: which locales we
  sell, their names, currency words, the voice we prefer, and the order of
  engines to try.

This script joins them and refuses to guess. A locale is routed to a model only
when that model documents the language (exactly, or by the base language, or as
the one unambiguous same-language variant such as ``bn-BD`` → Azure's
``bn-IN``), and every such decision is written into the output with the match
kind and the source, so a reviewer can tell an exact locale from a compromise.

Usage
-----
    python scripts/build_language_catalog.py --check   # exit 1 if the file drifted
    python scripts/build_language_catalog.py --write   # regenerate both artifacts
    python scripts/build_language_catalog.py --print   # dump to stdout, touch nothing

Exit codes: 0 ok, 1 drift (``--check`` only), 2 the data cannot produce a valid
catalogue (a locale with no documented engine, a provider with no source, ...).
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any, Iterable

REPO_ROOT = Path(__file__).resolve().parent.parent
DATA_DIR = REPO_ROOT / "scripts" / "data"
PROVIDER_DATA = DATA_DIR / "provider_languages.json"
LOCALE_DATA = DATA_DIR / "locale_catalog.json"
CATALOG_OUT = REPO_ROOT / "app" / "core" / "languages.json"
COVERAGE_OUT = REPO_ROOT / "app" / "core" / "provider_coverage.json"

SCHEMA = "voxdesk.languages/v1"
COVERAGE_SCHEMA = "voxdesk.provider_coverage/v1"
GENERATED_BY = "scripts/build_language_catalog.py --write"

#: How a resolved code relates to the locale it was resolved for.
MATCH_EXACT = "exact"          # the vendor documents this exact locale
MATCH_BASE = "base"            # the vendor documents the bare language (es, fr, hi)
MATCH_VARIANT = "variant"      # the vendor documents one and only one other region
                               # of the same language (bn-BD -> bn-IN)


class CatalogError(RuntimeError):
    """The inputs cannot produce a catalogue that is true."""


# --------------------------------------------------------------------------- #
# loading
# --------------------------------------------------------------------------- #

def _read_json(path: Path) -> dict[str, Any]:
    if not path.is_file():
        raise CatalogError(f"missing input file: {path}")
    with path.open(encoding="utf-8") as handle:
        data = json.load(handle)
    if not isinstance(data, dict):
        raise CatalogError(f"{path} must contain a JSON object")
    return data


def validate_provider_data(provider_data: dict[str, Any]) -> None:
    """Refuse a fact that has no citation, no date, or no codes.

    This is the guard that keeps the file from becoming a place where a plausible
    language list is pasted without a source: every provider entry must name the
    page it came from and the day it was read, and every model must list codes.
    """
    providers = provider_data.get("providers") or {}
    if not providers:
        raise CatalogError("provider_languages.json documents no providers")
    for name, spec in providers.items():
        if not spec.get("source"):
            raise CatalogError(f"provider {name!r} has no source URL: an uncited claim is not a fact")
        if not spec.get("retrieved"):
            raise CatalogError(f"provider {name!r} has no retrieval date")
        models = spec.get("models") or {}
        if not models:
            raise CatalogError(f"provider {name!r} documents no models")
        for model, model_spec in models.items():
            if not model_spec.get("codes"):
                raise CatalogError(f"provider {name!r} model {model!r} has no documented codes")


def load_inputs() -> tuple[dict[str, Any], dict[str, Any]]:
    """Read both halves and refuse to continue if a fact is unsourced."""
    provider_data = _read_json(PROVIDER_DATA)
    locale_data = _read_json(LOCALE_DATA)
    validate_provider_data(provider_data)
    if not (locale_data.get("locales") or {}):
        raise CatalogError("no locales to build")
    return provider_data, locale_data


# --------------------------------------------------------------------------- #
# resolution
# --------------------------------------------------------------------------- #

def documented_codes(provider_data: dict[str, Any], provider: str, model: str) -> list[str]:
    """The exact code list a model documents, or an empty list when unknown."""
    spec = ((provider_data.get("providers") or {}).get(provider) or {}).get("models") or {}
    return list((spec.get(model) or {}).get("codes") or ())


def _same_language_variants(codes: Iterable[str], locale: str) -> list[str]:
    base = locale.split("-")[0].lower()
    return sorted(
        code for code in codes
        if "-" in code and code.split("-")[0].lower() == base
    )


def resolve_code(codes: list[str], locale: str) -> tuple[str, str] | None:
    """Pick the documented code for ``locale``, or ``None`` when none applies.

    Order of preference is deliberate: an exact locale beats the bare language
    (it selects the regional acoustic model), and the bare language beats a
    *single* other region of the same language. More than one foreign region is
    ambiguous, so it resolves to nothing — picking one would be a guess between
    two dialects.
    """
    if not codes:
        return None
    lowered = {code.lower(): code for code in codes}
    if locale.lower() in lowered:
        return lowered[locale.lower()], MATCH_EXACT
    base = locale.split("-")[0].lower()
    if base in lowered:
        return lowered[base], MATCH_BASE
    variants = _same_language_variants(codes, locale)
    if len(variants) == 1:
        return variants[0], MATCH_VARIANT
    return None


def _model_order(provider: str, stt_models: dict[str, Any]) -> list[str]:
    return list((stt_models.get(provider) or {}).keys())


def resolve_stt(
    locale: str,
    *,
    provider_data: dict[str, Any],
    locale_data: dict[str, Any],
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """Resolve the primary STT block and the documented alternates for one locale."""
    stt_models = locale_data.get("stt_models") or {}
    preference = list(locale_data.get("stt_preference") or ())
    row = (locale_data.get("locales") or {}).get(locale) or {}
    filler = bool(row.get("filler_words"))
    resolved: list[dict[str, Any]] = []
    for provider in preference:
        for model in _model_order(provider, stt_models):
            codes = documented_codes(provider_data, provider, model)
            picked = resolve_code(codes, locale)
            if picked is None:
                continue
            code, match = picked
            spec = stt_models[provider][model]
            resolved.append(
                {
                    "provider": provider,
                    "model": model,
                    "language": code,
                    "match": match,
                    "source": str(spec.get("source") or ""),
                }
            )
            break  # one model per provider: the first documented one wins
    if not resolved:
        raise CatalogError(
            f"locale {locale!r} has no provider that documents it: "
            f"refusing to invent an engine for it"
        )
    primary = resolved[0]
    stt = {
        "provider": primary["provider"],
        "model": primary["model"],
        "language": primary["language"],
        "filler_words": filler,
    }
    # Alternates: the same provider adds nothing (if it is down, all its models
    # are down), so only *other* providers are offered as failover.
    alternates = [
        entry for entry in resolved[1:] if entry["provider"] != primary["provider"]
    ]
    return stt, alternates


# --------------------------------------------------------------------------- #
# building
# --------------------------------------------------------------------------- #

def build_coverage(provider_data: dict[str, Any]) -> dict[str, Any]:
    """The generated provider-fact file consumed by `app/core/i18n.py`."""
    providers: dict[str, Any] = {}
    for name in sorted(provider_data.get("providers") or {}):
        spec = provider_data["providers"][name]
        models = {
            model: {
                "codes": list(model_spec.get("codes") or ()),
                **(
                    {"section": model_spec["section"]}
                    if model_spec.get("section")
                    else {}
                ),
            }
            for model, model_spec in (spec.get("models") or {}).items()
        }
        entry: dict[str, Any] = {
            "kind": str(spec.get("kind") or "stt"),
            "source": str(spec.get("source") or ""),
            "retrieved": str(spec.get("retrieved") or ""),
            "models": models,
        }
        if spec.get("verified_subset"):
            entry["verified_subset"] = True
            entry["verified_subset_note"] = str(spec.get("verified_subset_note") or "")
        providers[name] = entry
    return {
        "schema": COVERAGE_SCHEMA,
        "generated_by": GENERATED_BY,
        "purpose": (
            "Machine-readable provider language facts, generated from "
            "scripts/data/provider_languages.json. Absent code = unknown support, "
            "never assumed support."
        ),
        "sources": {
            name: providers[name]["source"] for name in providers
        },
        "retrieved": str(provider_data.get("retrieved") or ""),
        "providers": providers,
    }


def build_catalog(
    provider_data: dict[str, Any],
    locale_data: dict[str, Any],
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Build both artifacts from the two inputs."""
    sources = {
        "deepgram_models": "https://developers.deepgram.com/docs/models-languages-overview",
        "deepgram_filler_words": "https://developers.deepgram.com/docs/filler-words",
        "deepgram_keyterm": "https://developers.deepgram.com/docs/keyterm",
        "elevenlabs_models": "https://elevenlabs.io/docs/overview/models",
        "azure_speech_languages": (
            "https://learn.microsoft.com/en-us/azure/ai-services/speech-service/language-support"
        ),
    }
    for name, spec in (provider_data.get("providers") or {}).items():
        sources[f"{name}_source"] = str(spec.get("source") or "")

    coverage = build_coverage(provider_data)

    stt_models: dict[str, Any] = {}
    for provider, models in (locale_data.get("stt_models") or {}).items():
        stt_models[provider] = {}
        for model, spec in models.items():
            codes = documented_codes(provider_data, provider, model)
            if not codes:
                raise CatalogError(
                    f"{provider}/{model} is configured in the catalog but documents no "
                    f"languages in provider_languages.json"
                )
            entry: dict[str, Any] = {"covers": codes}
            for flag in ("supports_keyterm", "supports_keywords", "filler_words"):
                if flag in spec:
                    entry[flag] = bool(spec[flag])
            entry["source"] = str(spec.get("source") or "")
            stt_models[provider][model] = entry

    locales: dict[str, Any] = {}
    for code, row in (locale_data.get("locales") or {}).items():
        stt, alternates = resolve_stt(
            code, provider_data=provider_data, locale_data=locale_data
        )
        entry: dict[str, Any] = {
            "name": str(row.get("name") or code),
            "native": str(row.get("native") or row.get("name") or code),
            "rtl": bool(row.get("rtl")),
            "meridiem": list(row.get("meridiem") or ["A M", "P M"]),
            "currency_word": str(row.get("currency_word") or "dollars"),
            "stt": stt,
        }
        if row.get("tts"):
            entry["tts"] = row["tts"]
        if row.get("tts_fallback"):
            entry["tts_fallback"] = row["tts_fallback"]
        if alternates:
            entry["stt_alternates"] = alternates
        locales[code] = entry

    catalog = {
        "schema": SCHEMA,
        "generated_by": GENERATED_BY,
        "purpose": (
            "Per-locale STT and TTS resolution. A locale is only listed here when the "
            "named provider documents support for it; an unsupported locale falls back "
            "to the default rather than being spoken with the wrong accent. Generated "
            "from scripts/data/{provider_languages,locale_catalog}.json — edit those, "
            "not this file."
        ),
        "sources": sources,
        "notes": [
            "eleven_flash_v2_5 covers every eleven_multilingual_v2 language plus hu, no, vi. "
            "It does NOT cover Bengali (bn) or Turkish outside those lists, so a locale whose "
            "TTS model is not listed for it must name a different provider.",
            "Deepgram nova-3 covers Bengali (bn) monolingually and in its multilingual model, "
            "so Bengali no longer needs the nova-2 fallback it used before.",
            "nova-2's documented code list is written out in full: it has no bn and no ar, so "
            "it is not a Bengali or Arabic fallback, whatever a '*' placeholder once implied.",
            "filler_words is English-only on the Nova family; it is disabled for every other "
            "locale here rather than sent and ignored.",
            "Each stt_alternates entry carries the match kind: 'exact' is the vendor's own "
            "locale, 'base' is its bare language, 'variant' is the single other region of the "
            "same language the vendor documents (bn-BD -> Azure bn-IN).",
        ],
        "default": str(locale_data.get("default") or "en-US"),
        "stt_models": stt_models,
        "provider_coverage_file": COVERAGE_OUT.name,
        "locales": locales,
    }
    return catalog, coverage


# --------------------------------------------------------------------------- #
# io
# --------------------------------------------------------------------------- #

def dump(payload: dict[str, Any]) -> str:
    """Stable, review-friendly JSON: two-space indent, real Unicode, final newline."""
    return json.dumps(payload, indent=2, ensure_ascii=False, sort_keys=False) + "\n"


def _label(path: Path) -> str:
    """Repo-relative when possible, absolute otherwise (tests use temp dirs)."""
    try:
        return str(path.relative_to(REPO_ROOT))
    except ValueError:
        return str(path)


def _diff_summary(path: Path, expected: str) -> str:
    actual = path.read_text(encoding="utf-8") if path.is_file() else ""
    if actual == expected:
        return ""
    import difflib

    diff = difflib.unified_diff(
        actual.splitlines(keepends=True),
        expected.splitlines(keepends=True),
        fromfile=f"{path} (on disk)",
        tofile=f"{path} (regenerated)",
        n=2,
    )
    lines = list(diff)
    return "".join(lines[:80])


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--check", action="store_true", help="fail if the artifacts drifted")
    mode.add_argument("--write", action="store_true", help="regenerate the artifacts")
    mode.add_argument("--print", dest="print_only", action="store_true", help="dump to stdout")
    args = parser.parse_args(argv)

    try:
        provider_data, locale_data = load_inputs()
        catalog, coverage = build_catalog(provider_data, locale_data)
    except CatalogError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 2

    catalog_text = dump(catalog)
    coverage_text = dump(coverage)

    if args.print_only:
        sys.stdout.write(catalog_text)
        return 0

    if args.write:
        CATALOG_OUT.write_text(catalog_text, encoding="utf-8")
        COVERAGE_OUT.write_text(coverage_text, encoding="utf-8")
        print(f"wrote {_label(CATALOG_OUT)} ({len(catalog['locales'])} locales)")
        print(f"wrote {_label(COVERAGE_OUT)}")
        for code, row in catalog["locales"].items():
            alternates = ", ".join(
                f"{alt['provider']}/{alt['language']}({alt['match']})"
                for alt in row.get("stt_alternates") or ()
            ) or "none documented"
            print(f"  {code:6s} stt={row['stt']['provider']}/{row['stt']['language']}"
                  f"  alternates: {alternates}")
        return 0

    drifted = False
    for path, expected in ((CATALOG_OUT, catalog_text), (COVERAGE_OUT, coverage_text)):
        summary = _diff_summary(path, expected)
        if summary:
            drifted = True
            print(f"DRIFT: {_label(path)}")
            sys.stdout.write(summary)
    if drifted:
        print("run: python scripts/build_language_catalog.py --write", file=sys.stderr)
        return 1
    print("language catalog is up to date with its data sources")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
