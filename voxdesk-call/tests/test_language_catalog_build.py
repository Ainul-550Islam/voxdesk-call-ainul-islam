"""L1: `scripts/build_language_catalog.py` — the catalogue is generated, and it is true.

What is being pinned here is not that the script runs, but that the *generated
artifacts agree with the vendor facts they claim to be based on*:

* the committed `languages.json` / `provider_coverage.json` are exactly what the
  data files produce (`--check` exits 0), so nobody can hand-edit a language
  claim back in;
* every code the catalogue routes to is present in that provider's documented
  code list — no locale is invented, and no wildcard is allowed back in;
* nova-2 carries its real table, which contains neither `bn` nor `ar`;
* the one compromise in the catalogue (Bengali falling back to Azure's `bn-IN`
  because Azure documents no `bn-BD`) is labelled `variant` rather than silently
  presented as an exact locale;
* a provider without a source URL cannot enter the catalogue at all.
"""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "scripts"))

import build_language_catalog as builder  # noqa: E402

from app.core.i18n import (  # noqa: E402
    CATALOG,
    LANGUAGES,
    PROVIDER_COVERAGE,
    STT_MODEL_COVERAGE,
    model_covers,
)

PROVIDER_DATA = json.loads((REPO / "scripts/data/provider_languages.json").read_text(encoding="utf-8"))
LOCALE_DATA = json.loads((REPO / "scripts/data/locale_catalog.json").read_text(encoding="utf-8"))


# --------------------------------------------------------------------------- #
# the artifacts are generated, not hand-edited
# --------------------------------------------------------------------------- #

def test_the_committed_catalog_is_what_the_data_produces():
    """`--check` is the whole contract: drift is a failure, not a warning."""
    result = subprocess.run(
        [sys.executable, str(REPO / "scripts/build_language_catalog.py"), "--check"],
        capture_output=True,
        text=True,
        cwd=REPO,
    )
    assert result.returncode == 0, result.stdout + result.stderr


def test_generation_is_deterministic():
    first, first_cov = builder.build_catalog(*builder.load_inputs())
    second, second_cov = builder.build_catalog(*builder.load_inputs())
    assert builder.dump(first) == builder.dump(second)
    assert builder.dump(first_cov) == builder.dump(second_cov)


def test_the_catalog_says_it_is_generated_and_names_the_data_files():
    assert CATALOG["generated_by"] == "scripts/build_language_catalog.py --write"
    assert "scripts/data/" in CATALOG["purpose"]
    assert CATALOG["provider_coverage_file"] == "provider_coverage.json"


def test_the_coverage_file_is_generated_from_the_same_input():
    assert PROVIDER_COVERAGE["generated_by"] == "scripts/build_language_catalog.py --write"
    assert PROVIDER_COVERAGE["retrieved"] == PROVIDER_DATA["retrieved"]
    assert set(PROVIDER_COVERAGE["providers"]) == set(PROVIDER_DATA["providers"])


# --------------------------------------------------------------------------- #
# every routed code is a documented code
# --------------------------------------------------------------------------- #

def test_every_primary_stt_code_is_documented_by_its_provider():
    for code, profile in LANGUAGES.items():
        assert model_covers(profile.stt_provider, profile.stt_model, profile.stt_language), (
            f"{code} routes to {profile.stt_provider}/{profile.stt_model} "
            f"with undocumented language {profile.stt_language!r}"
        )


def test_every_alternate_is_documented_in_the_vendors_own_list():
    for code, profile in LANGUAGES.items():
        for alternate in profile.stt_alternates:
            documented = {
                item.lower()
                for item in (
                    ((PROVIDER_DATA["providers"].get(alternate.provider) or {}).get("models") or {})
                    .get(alternate.model, {})
                    .get("codes", [])
                )
            }
            assert alternate.language.lower() in documented, (
                f"{code}: {alternate.provider} alternate {alternate.language!r} is not in the "
                f"vendor's documented list {sorted(documented)[:8]}…"
            )


def test_every_locale_has_a_documented_alternate_engine():
    missing = [code for code, profile in LANGUAGES.items() if not profile.stt_alternates]
    assert missing == []


def test_no_wildcard_survives_in_any_coverage_table():
    for provider, models in STT_MODEL_COVERAGE.items():
        for model, codes in models.items():
            assert "*" not in codes, f"{provider}/{model} still claims a wildcard"


def test_nova2_does_not_claim_bengali_or_arabic():
    """The old `"*"` placeholder made nova-2 look like a Bengali fallback."""
    nova2 = STT_MODEL_COVERAGE["deepgram"]["nova-2"]
    assert "bn" not in nova2
    assert "ar" not in nova2
    assert {"en", "es", "fr", "hi", "pt-BR"} <= nova2


def test_nova3_still_documents_bengali():
    assert "bn" in STT_MODEL_COVERAGE["deepgram"]["nova-3"]


# --------------------------------------------------------------------------- #
# the compromises are labelled
# --------------------------------------------------------------------------- #

def test_bengali_falls_back_to_azure_bn_in_and_is_labelled_a_variant():
    alternates = {alt.provider: alt for alt in LANGUAGES["bn-BD"].stt_alternates}
    assert alternates["azure"].language == "bn-IN"
    assert alternates["azure"].match == "variant"
    assert alternates["azure"].source.startswith("https://learn.microsoft.com/")


def test_azure_never_claims_a_bangladeshi_locale_it_does_not_document():
    azure_codes = {code.lower() for code in STT_MODEL_COVERAGE["azure"]["default"]}
    assert "bn-bd" not in azure_codes
    assert "bn-in" in azure_codes


def test_exact_matches_are_preferred_over_the_base_language():
    """`en-GB` must select the British model, not generic `en`."""
    assert LANGUAGES["en-GB"].stt_language == "en-GB"
    assert LANGUAGES["es-MX"].stt_language == "es"       # nova-3 documents no es-MX
    alternates = {alt.provider: alt for alt in LANGUAGES["es-MX"].stt_alternates}
    assert alternates["azure"].language == "es-MX"       # Azure documents it exactly
    assert alternates["azure"].match == "exact"


def test_the_alternate_language_is_the_providers_code_not_the_locale():
    """A failover must send Azure `es-MX`, not Deepgram's `es`."""
    alternates = {alt.provider: alt for alt in LANGUAGES["es-MX"].stt_alternates}
    assert alternates["azure"].language != LANGUAGES["es-MX"].stt_language


# --------------------------------------------------------------------------- #
# the builder refuses to guess
# --------------------------------------------------------------------------- #

def test_resolve_prefers_exact_then_base_then_a_single_variant():
    assert builder.resolve_code(["en-US", "en"], "en-US") == ("en-US", builder.MATCH_EXACT)
    assert builder.resolve_code(["es", "es-419"], "es-MX") == ("es", builder.MATCH_BASE)
    assert builder.resolve_code(["bn-IN"], "bn-BD") == ("bn-IN", builder.MATCH_VARIANT)


def test_two_foreign_regions_are_ambiguous_so_nothing_is_chosen():
    assert builder.resolve_code(["en-GB", "en-AU"], "en-US") is None


def test_an_undocumented_language_resolves_to_nothing():
    assert builder.resolve_code(["de", "fr"], "hi-IN") is None
    assert builder.resolve_code([], "en-US") is None


def test_a_provider_without_a_source_is_refused():
    provider_data, _ = builder.load_inputs()
    broken = json.loads(json.dumps(provider_data))
    broken["providers"]["azure"]["source"] = ""
    with pytest.raises(builder.CatalogError) as excinfo:
        builder.validate_provider_data(broken)
    assert "azure" in str(excinfo.value)


def test_a_provider_without_a_retrieval_date_is_refused():
    provider_data, _ = builder.load_inputs()
    broken = json.loads(json.dumps(provider_data))
    broken["providers"]["deepgram"]["retrieved"] = ""
    with pytest.raises(builder.CatalogError):
        builder.validate_provider_data(broken)


def test_a_locale_with_no_documented_engine_cannot_be_built():
    provider_data, locale_data = builder.load_inputs()
    with pytest.raises(builder.CatalogError) as excinfo:
        builder.resolve_stt("xx-XX", provider_data=provider_data, locale_data=locale_data)
    assert "refusing to invent an engine" in str(excinfo.value)


def test_the_builder_reports_drift_as_a_failure(tmp_path, monkeypatch):
    """`--check` must fail loudly when the file on disk stops matching the data."""
    provider_data, locale_data = builder.load_inputs()
    catalog, _ = builder.build_catalog(provider_data, locale_data)
    drifted = json.loads(json.dumps(catalog))
    drifted["locales"]["bn-BD"]["stt"]["language"] = "bn-BD"     # a lie
    monkeypatch.setattr(builder, "CATALOG_OUT", tmp_path / "languages.json")
    monkeypatch.setattr(builder, "COVERAGE_OUT", tmp_path / "provider_coverage.json")
    builder.CATALOG_OUT.write_text(builder.dump(drifted), encoding="utf-8")
    builder.COVERAGE_OUT.write_text(
        builder.dump(builder.build_coverage(provider_data)), encoding="utf-8"
    )
    assert builder.main(["--check"]) == 1
    assert builder.main(["--write"]) == 0
    assert builder.main(["--check"]) == 0


# --------------------------------------------------------------------------- #
# the product half is preserved
# --------------------------------------------------------------------------- #

def test_the_locale_set_is_the_curated_one():
    assert list(CATALOG["locales"]) == list(LOCALE_DATA["locales"])
    assert len(CATALOG["locales"]) == 13


def test_tts_choices_are_untouched_by_the_generator():
    """L1 changes where the *facts* come from, not which voice speaks Bengali."""
    assert CATALOG["locales"]["bn-BD"]["tts"]["provider"] == "azure"
    assert CATALOG["locales"]["bn-BD"]["tts"]["voice"] == "bn-BD-NabanitaNeural"
    assert CATALOG["locales"]["en-US"]["tts"]["model"] == "eleven_flash_v2"
    assert len(CATALOG["locales"]["bn-BD"]["tts_fallback"]) == 2


def test_filler_words_stay_english_only():
    english = {code for code in CATALOG["locales"] if code.startswith("en")}
    assert all(CATALOG["locales"][code]["stt"]["filler_words"] for code in english)
    assert not any(
        row["stt"]["filler_words"]
        for code, row in CATALOG["locales"].items()
        if not code.startswith("en")
    )
