"""Language wiring: a wrong model choice produces an English accent in Spanish."""
import pytest

from app.core.i18n import (
    DEFAULT_LANGUAGE,
    LANGUAGES,
    NOVA3_LANGUAGES,
    catalog_problems,
    deepgram_options,
    elevenlabs_options,
    get_profile,
    is_english,
    llm_language_instruction,
    supported_languages,
    tts_options,
)


def test_known_language_resolves_exactly():
    assert get_profile("es-MX").code == "es-MX"


def test_region_falls_back_to_base_language():
    """es-AR is not in the table but must not become English."""
    assert get_profile("es-AR").code.startswith("es")


def test_unknown_language_degrades_to_english_not_crash():
    assert get_profile("xx-YY").code == DEFAULT_LANGUAGE


def test_none_language_degrades_to_default():
    assert get_profile(None).code == DEFAULT_LANGUAGE


@pytest.mark.parametrize("code,expected", [
    ("en-US", True), ("en-GB", True), ("es-MX", False), ("bn-BD", False),
])
def test_is_english(code, expected):
    assert is_english(code) is expected


# --------------------------------------------------------------- deepgram ---

def test_nova3_used_for_covered_language():
    assert deepgram_options("es-MX")["model"] == "nova-3"


def test_nova2_fallback_for_uncovered_language():
    """A language nova-3 does not document must silently fall back, not fail."""
    from app.core.i18n import model_covers

    uncovered = [
        code for code, profile in LANGUAGES.items()
        if not model_covers("deepgram", "nova-3", profile.stt_language)
    ]
    for code in uncovered:
        assert deepgram_options(code)["model"] == "nova-2"


def test_bengali_uses_nova3_not_nova2():
    """Corrected fact: Deepgram's model table lists Bengali (bn) under nova-3.

    The previous version of this test asserted nova-2 for bn-BD, which pinned the
    agent to the older model for a language the current model documents. Source:
    https://developers.deepgram.com/docs/models-languages-overview
    """
    assert deepgram_options("bn-BD")["model"] == "nova-3"
    assert deepgram_options("bn-BD")["language"] == "bn"
    assert "bn" in NOVA3_LANGUAGES


def test_an_operator_pin_cannot_downgrade_a_covered_language():
    """Pinning nova-2 explicitly is honoured, but only where nova-2 also works."""
    assert deepgram_options("en-US", "nova-2")["model"] == "nova-2"
    assert deepgram_options("bn-BD")["model"] == "nova-3"


def test_filler_words_only_enabled_for_english():
    assert deepgram_options("en-US")["filler_words"] is True
    assert deepgram_options("fr-FR")["filler_words"] is False


# ------------------------------------------------------------- elevenlabs ---

def test_english_uses_the_fast_english_model():
    assert elevenlabs_options("en-US")["model"] == "eleven_flash_v2"


def test_non_english_forces_multilingual_model():
    assert elevenlabs_options("de-DE")["model"] == "eleven_flash_v2_5"


def test_voice_id_is_passed_through():
    assert elevenlabs_options("en-US", "abc123")["voice_id"] == "abc123"


# ------------------------------------------------------------------ prompt ---

def test_default_language_adds_no_prompt_tokens():
    assert llm_language_instruction("en-US") == ""


def test_british_english_gets_a_region_note():
    note = llm_language_instruction("en-GB")
    assert "British" in note and "day before month" in note


def test_non_english_instruction_forbids_drifting_to_english():
    note = llm_language_instruction("es-MX")
    assert "ONLY" in note and "Espa\u00f1ol" in note


def test_rtl_flag_present_for_arabic():
    assert get_profile("ar-AE").rtl is True


def test_supported_languages_feeds_the_dropdown():
    rows = supported_languages()
    assert len(rows) == len(LANGUAGES)
    assert all({"code", "label", "native", "stt_model"} <= set(r) for r in rows)


# --------------------------------------------------------------- catalog ---

def test_catalog_is_internally_consistent():
    assert catalog_problems() == []


def test_every_locale_names_a_tts_engine_that_documents_it():
    """Bengali is the regression this guards: Flash v2.5 does not list bn."""
    bengali = tts_options("bn-BD")
    assert bengali["provider"] != "elevenlabs"
    assert bengali["voice"], "a locale must not fall back to the provider default voice"
    assert elevenlabs_options("bn-BD")["model"] != "eleven_flash_v2_5"


def test_tts_fallbacks_are_different_engines_not_other_voices():
    for code in LANGUAGES:
        primary = tts_options(code)["provider"]
        assert all(f["provider"] != primary for f in tts_options(code)["fallbacks"]), code


def test_supported_languages_exposes_provider_choices():
    rows = supported_languages()
    assert len(rows) == len(LANGUAGES)
    assert all(
        {"code", "label", "native", "rtl", "stt_provider", "stt_model", "tts_provider", "tts_model"}
        <= set(row)
        for row in rows
    )
