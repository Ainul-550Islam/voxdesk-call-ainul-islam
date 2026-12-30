"""Every locale must resolve to an STT engine and a TTS engine that can speak it.

This is the matrix, not a spot check: a locale that resolves to a model which
cannot say it is worse than an unsupported locale, because it looks configured
and produces an English accent reading Bengali. The assertions below are the
contract `app/core/languages.json` has to satisfy, and the downstream resolver
has to honour.
"""
from __future__ import annotations

import pytest

from app.agent.language import (
    MULTILINGUAL_CODES,
    resolve_language_config,
    supported_languages_catalog,
)
from app.core.i18n import (
    LANGUAGES,
    model_covers,
    supported_languages,
    tts_options,
)

LOCALES = sorted(LANGUAGES)


# ------------------------------------------------------------------ stt ---

@pytest.mark.parametrize("code", LOCALES)
def test_every_locale_has_an_stt_model_that_documents_it(code):
    profile = LANGUAGES[code]
    assert profile.stt_provider, f"{code} has no STT provider"
    assert profile.stt_model, f"{code} has no STT model"
    assert model_covers(profile.stt_provider, profile.stt_model, profile.stt_language), (
        f"{code} resolves to {profile.stt_provider}/{profile.stt_model}, which does not "
        f"document {profile.stt_language}"
    )


@pytest.mark.parametrize("code", LOCALES)
def test_stt_language_is_the_locale_not_the_region(code):
    """Deepgram takes `es`, not `es-MX`; sending the region is a rejected request."""
    resolved = resolve_language_config(code)
    assert resolved.stt_language == LANGUAGES[code].stt_language
    assert resolved.stt_provider == LANGUAGES[code].stt_provider


def test_bengali_no_longer_falls_back_to_the_older_model():
    resolved = resolve_language_config("bn-BD")
    assert resolved.stt_model == "nova-3"
    assert resolved.stt_language == "bn"


# ------------------------------------------------------------------ tts ---

@pytest.mark.parametrize("code", LOCALES)
def test_every_locale_has_a_tts_engine_and_a_voice(code):
    speech = tts_options(code)
    assert speech["provider"], f"{code} has no TTS provider"
    assert speech["model"], f"{code} has no TTS model"
    # Every non-English locale names an explicit voice; the provider default
    # voice is the classic way to ship the wrong accent unnoticed.
    if not code.startswith("en"):
        assert speech["voice"] or speech["provider"] == "elevenlabs", (
            f"{code} relies on the {speech['provider']} default voice"
        )


@pytest.mark.parametrize("code", LOCALES)
def test_resolver_reports_the_same_engine_the_catalog_names(code):
    resolved = resolve_language_config(code)
    speech = tts_options(code)
    assert resolved.tts_provider == speech["provider"]
    assert resolved.tts_model == speech["model"]
    assert resolved.tts_voice == speech["voice"]


def test_bengali_is_not_sent_to_a_model_without_bengali():
    """ElevenLabs Flash v2.5's language list does not include bn."""
    resolved = resolve_language_config("bn-BD")
    assert resolved.tts_provider != "elevenlabs"
    assert resolved.tts_voice == "bn-BD-NabanitaNeural"
    assert resolved.tts_voice_alternate == "bn-BD-PradeepNeural"
    fallback_providers = {item["provider"] for item in resolved.tts_fallbacks}
    assert "elevenlabs" in fallback_providers


# ------------------------------------------------------------- auto-detect ---

@pytest.mark.parametrize("code", sorted(MULTILINGUAL_CODES))
def test_auto_detect_mode_still_resolves(code):
    resolved = resolve_language_config(code)
    assert resolved.is_multilingual is True
    assert resolved.stt_language == "multi"
    assert resolved.stt_model == "nova-3"


# ----------------------------------------------------------- catalog parity ---

def test_the_three_catalogs_agree():
    """i18n, the agent resolver and the dashboard dropdown must not drift."""
    dashboard = {row["code"]: row for row in supported_languages()}
    agent = {row["code"]: row for row in supported_languages_catalog() if not row["multilingual"]}
    assert set(dashboard) == set(LANGUAGES)
    assert set(agent) == set(LANGUAGES)
    for code, profile in LANGUAGES.items():
        assert dashboard[code]["stt_model"] == profile.stt_model
        assert agent[code]["deepgram_model"] == profile.stt_model


def test_agent_catalog_publishes_the_full_matrix_plus_auto():
    rows = supported_languages_catalog()
    assert len(rows) == len(LANGUAGES) + 1
    assert sum(1 for row in rows if row["multilingual"]) == 1
