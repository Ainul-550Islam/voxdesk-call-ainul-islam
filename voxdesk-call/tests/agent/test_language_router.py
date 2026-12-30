"""F1: `LanguageRouter.choose(locale, kind)` — one answer to "which engine, at what cost, then what?".

The rules this file pins are the ones that are easy to get silently wrong:

* coverage is what makes an engine a candidate — Bengali is not routed to a model
  that cannot say it, however cheap that model is;
* an unverified price is **unknown, never zero** (`docs/CAPACITY_MODEL.md` is the
  only price source here), and unknown sorts *last*;
* a provider with no real adapter is never a candidate, so a failover can never
  land on something that produces silence;
* the locale catalogue's primary stays primary — price orders the fallbacks, it
  does not overrule a documented native-voice decision;
* `resolve_language_config()` and the router cannot disagree.
"""

from __future__ import annotations

import pytest

from app.agent.language import LANGUAGES as RUNTIME_LANGUAGES
from app.agent.language import resolve_language_config
from app.agent.providers.language_router import (
    KINDS,
    PRICE_SOURCE,
    PROVIDER_PRICES,
    LanguageRouter,
)
from app.agent.providers.registry import TTS_PROVIDER_CATALOG
from app.core.i18n import LANGUAGES, get_profile

LOCALES = sorted(LANGUAGES)


# --------------------------------------------------------------------------- #
# the interface
# --------------------------------------------------------------------------- #

def test_every_locale_routes_both_stages():
    for locale in LOCALES:
        for kind in KINDS:
            routing = LanguageRouter.choose(locale, kind)
            assert routing.primary.provider
            assert routing.primary.model
            assert routing.locale == get_profile(locale).code
            assert routing.reason


def test_an_unknown_kind_is_refused_rather_than_guessed():
    with pytest.raises(ValueError):
        LanguageRouter.choose("en-US", "llm")


def test_an_unknown_locale_degrades_the_way_the_catalogue_does():
    """`get_profile` degrades to the default locale; the router must not invent."""
    assert LanguageRouter.choose("zz-ZZ", "tts").locale == get_profile("zz-ZZ").code


# --------------------------------------------------------------------------- #
# coverage beats price
# --------------------------------------------------------------------------- #

def test_bengali_tts_is_the_native_azure_voice_not_the_cheaper_engine():
    routing = LanguageRouter.choose("bn-BD", "tts")
    assert routing.primary.provider == "azure"
    assert routing.primary.voice == "bn-BD-NabanitaNeural"
    # ElevenLabs is a documented *fallback* for Bengali, never the primary, even
    # though it is the only candidate with a verified price.
    assert routing.primary.provider != "elevenlabs"


def test_every_candidate_has_a_real_adapter():
    for locale in LOCALES:
        for kind in KINDS:
            routing = LanguageRouter.choose(locale, kind)
            catalog = TTS_PROVIDER_CATALOG if kind == "tts" else None
            if catalog is not None:
                for candidate in routing.candidates:
                    assert getattr(catalog[candidate.provider], "implemented", False), (
                        candidate.provider
                    )


# --------------------------------------------------------------------------- #
# money: verified only, unknown last
# --------------------------------------------------------------------------- #

def test_prices_only_come_from_the_documented_table():
    assert PRICE_SOURCE.startswith("docs/CAPACITY_MODEL.md")
    assert PROVIDER_PRICES["stt"]["deepgram"] == pytest.approx(0.00430)
    assert PROVIDER_PRICES["tts"]["elevenlabs"] == pytest.approx(0.02400)


def test_an_unverified_price_stays_unknown():
    """Azure's per-minute price is not in the documented table, so it is `None`.

    It must never be coerced to `0.0`, which would make the most expensive engine
    look free (`app/ai/costs.py` keeps the same rule).
    """
    routing = LanguageRouter.choose("bn-BD", "tts")
    assert routing.primary.provider == "azure"
    assert routing.primary.usd_per_minute is None
    assert routing.primary.priced is False
    # `unpriced` names the *fallbacks* that will cost something you cannot see yet.
    assert routing.unpriced == ("google",)


def test_priced_fallbacks_come_before_unpriced_ones():
    routing = LanguageRouter.choose("bn-BD", "tts")
    priced_flags = [f.priced for f in routing.fallbacks]
    assert priced_flags == sorted(priced_flags, reverse=True), routing.fallbacks


def test_cheapest_verified_ignores_unpriced_candidates():
    routing = LanguageRouter.choose("bn-BD", "tts")
    cheapest = routing.cheapest_verified
    assert cheapest is not None
    assert cheapest.priced is True
    assert cheapest.provider == "elevenlabs"


def test_a_locale_with_no_verified_price_reports_none():
    routing = LanguageRouter.choose("bn-BD", "tts", available=lambda p: p == "azure")
    assert routing.cheapest_verified is None


# --------------------------------------------------------------------------- #
# STT fallbacks never claim coverage the docs do not state
# --------------------------------------------------------------------------- #

def test_stt_does_not_offer_nova2_as_a_bengali_fallback():
    """nova-2's documented code list has no `bn`: it cannot transcribe Bengali.

    L1 replaced the old ``"*"`` placeholder with nova-2's real table, so this can
    now be checked against the vendor's own list instead of against a comment.
    """
    routing = LanguageRouter.choose("bn-BD", "stt")
    assert routing.primary.model == "nova-3"
    assert "nova-2" not in [f.model for f in routing.fallbacks]


def test_the_bengali_fallback_is_the_documented_bn_in_model_and_says_so():
    """Azure documents `bn-IN` and no `bn-BD`. The compromise is stated, not hidden."""
    routing = LanguageRouter.choose("bn-BD", "stt")
    fallback = next(f for f in routing.fallbacks if f.provider == "azure")
    assert fallback.language == "bn-IN"
    assert fallback.language != "bn-BD"
    assert "bn-IN" in routing.reason and "variant" in routing.reason


def test_every_locale_has_at_least_one_documented_stt_fallback():
    """L1 transcribed a second vendor's table, so no locale is single-engine any more."""
    without = [code for code in LOCALES if not LanguageRouter.choose(code, "stt").fallbacks]
    assert without == []


def test_a_locale_with_no_available_alternate_says_why():
    routing = LanguageRouter.choose("bn-BD", "stt", available=lambda p: p == "deepgram")
    assert routing.fallbacks == ()
    assert "documented model for bn-BD" in routing.reason


# --------------------------------------------------------------------------- #
# the injected predicate filters fallbacks, never the primary
# --------------------------------------------------------------------------- #

def test_available_filters_fallbacks():
    routing = LanguageRouter.choose("bn-BD", "tts", available=lambda p: p == "google")
    assert routing.primary.provider == "azure"           # primary is never filtered out
    assert [f.provider for f in routing.fallbacks] == ["google"]


# --------------------------------------------------------------------------- #
# router and resolver cannot disagree
# --------------------------------------------------------------------------- #

@pytest.mark.parametrize("locale", LOCALES)
def test_resolve_language_config_uses_the_router(locale: str):
    profile = resolve_language_config(locale)
    stt = LanguageRouter.choose(locale, "stt").primary
    tts = LanguageRouter.choose(locale, "tts").primary
    assert (profile.stt_provider, profile.stt_model, profile.stt_language) == (
        stt.provider,
        stt.model,
        stt.language,
    )
    assert (profile.tts_provider, profile.tts_model, profile.tts_language) == (
        tts.provider,
        tts.model,
        tts.language,
    )
    assert profile.tts_voice == tts.voice


@pytest.mark.parametrize("locale", LOCALES)
def test_resolver_fallbacks_are_the_router_fallbacks(locale: str):
    profile = resolve_language_config(locale)
    expected = [f.as_dict() for f in LanguageRouter.choose(locale, "tts").fallbacks]
    assert list(profile.tts_fallbacks) == expected


def test_the_multilingual_mode_still_short_circuits():
    """`multi` is not a locale: it names the vendor's own detection mode."""
    profile = resolve_language_config("multi")
    assert profile.is_multilingual is True
    assert profile.stt_model == "nova-3"
    assert profile.code == "multi"


def test_the_runtime_catalogue_is_still_the_locale_catalogue():
    """`LANGUAGES` is re-exported by the runtime layer; a divergence would mean
    two answers to "which locales exist"."""
    assert set(RUNTIME_LANGUAGES) == set(LANGUAGES)
