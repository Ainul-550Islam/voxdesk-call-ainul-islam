"""P32: a language cannot be enabled without its safety phrases, and STOP works per language.

Covers the phrases file (validated at load), the keyword path that STOP and HELP take in both
inbound handlers, the AI disclosure and "I want a person" checks, the enable gate, and the agent
gate. The keyword functions are the same ones the inbound SMS handlers call.
"""

from __future__ import annotations

import pytest

from app.agent.language import build_language_policy, resolve_language_config
from app.channels import messaging
from app.core import data_policy, safety_phrases
from app.core.safety_phrases import (
    LanguageNotReadyError,
    SafetyPhraseError,
    classify_keyword,
    disable_language,
    enable_language,
    enabled_languages,
    is_language_ready,
    keyword_language,
    load_phrases,
    missing_fields,
    normalize_keyword,
    wants_human,
)
from app.messaging import sms
from app.services.language_roundtrip_service import SAMPLE_SENTENCES
from tests.conftest import auth_headers

pytestmark = pytest.mark.asyncio


@pytest.fixture()
def enablement_store(tmp_path, monkeypatch):
    path = tmp_path / "language_enablement.json"
    monkeypatch.setattr(safety_phrases, "ENABLEMENT_STORE_PATH", path)
    return path


# ------------------------------------------------------------- the phrases file


def test_phrases_file_covers_exactly_the_languages_with_round_trip_sentences():
    assert set(load_phrases()) == set(SAMPLE_SENTENCES)


def test_every_shipped_language_has_all_required_fields():
    for code in load_phrases():
        assert missing_fields(code) == [], code
        assert is_language_ready(code), code


def test_a_language_without_phrases_is_not_ready():
    assert missing_fields("ta") == list(safety_phrases.ENABLE_REQUIRED)
    assert is_language_ready("ta") is False


def test_a_regional_tag_resolves_to_its_base_language():
    assert is_language_ready("es-MX") is True
    assert is_language_ready("pt-BR") is True


def _write(tmp_path, text: str):
    path = tmp_path / "phrases.yaml"
    path.write_text(text, encoding="utf-8")
    return path


def test_loader_rejects_a_missing_field(tmp_path):
    path = _write(
        tmp_path,
        'es:\n  ai_disclosure: "Soy IA."\n  ai_terms: ["ia"]\n  opt_out_words: ["parar"]\n',
    )
    with pytest.raises(SafetyPhraseError, match="missing fields"):
        load_phrases(path)


def test_loader_rejects_a_reply_without_the_business_placeholder(tmp_path):
    fields = (
        'ai_disclosure: "Soy IA."\n  ai_terms: ["ia"]\n  opt_out_words: ["parar"]\n'
        '  human_request: ["persona"]\n  complaint: []\n'
        '  opt_out_reply: "Adios"\n  help_reply: "Ayuda {business}"\n'
    )
    path = _write(tmp_path, "es:\n  " + fields)
    with pytest.raises(SafetyPhraseError, match="business"):
        load_phrases(path)


def test_loader_rejects_an_opt_out_word_shared_by_two_languages(tmp_path):
    body = (
        'ai_disclosure: "x"\n  ai_terms: ["ia"]\n  opt_out_words: ["parar"]\n'
        '  human_request: ["persona"]\n  complaint: []\n'
        '  opt_out_reply: "{business}"\n  help_reply: "{business}"\n'
    )
    path = _write(tmp_path, "es:\n  " + body + "pt:\n  " + body.replace("parar", "PARAR"))
    with pytest.raises(SafetyPhraseError, match="both"):
        load_phrases(path)


def test_loader_rejects_a_code_that_is_not_in_the_provider_catalog(tmp_path):
    body = (
        'ai_disclosure: "x"\n  ai_terms: ["ia"]\n  opt_out_words: ["zzz"]\n'
        '  human_request: ["persona"]\n  complaint: []\n'
        '  opt_out_reply: "{business}"\n  help_reply: "{business}"\n'
    )
    path = _write(tmp_path, "tlh:\n  " + body)
    with pytest.raises(SafetyPhraseError, match="catalog"):
        load_phrases(path)


# ------------------------------------------------------------- STOP per language


@pytest.mark.parametrize(
    "text, language",
    [
        ("PARAR", "es"),
        ("ARRÊT", "fr"),
        ("ÇIKIŞ", "tr"),
        ("İPTAL", "tr"),
        ("退订", "zh"),
        ("配信停止", "ja"),
        ("बंद करो", "hi"),
        ("dừng", "vi"),
        ("BERHENTI", "id"),
        ("ОТПИСАТЬСЯ", "ru"),
        ("수신거부", "ko"),
        ("Stop!", "en"),
    ],
)
def test_stop_word_is_recognised_in_its_language(text, language):
    assert classify_keyword(text) == "stop"
    assert keyword_language(normalize_keyword(text)) == language


def test_ordinary_sentences_are_not_stop_words():
    for text in ("Quiero cancelar mi cita", "please stop by at 3", "Can I book for tomorrow?"):
        assert classify_keyword(text) is None, text


def test_english_start_and_help_keep_working():
    assert classify_keyword("START") == "start"
    assert classify_keyword("Help") == "help"


def test_normaliser_keeps_non_latin_letters_and_drops_punctuation():
    assert normalize_keyword("¡ARRÊT!") == "arrêt"
    assert normalize_keyword("退订。") == "退订"


def test_stop_confirmation_is_in_the_callers_language():
    assert "dado de baja" in messaging.opt_out_confirmation("Acme", "es")
    assert "désabonné" in messaging.opt_out_confirmation("Acme", "fr")
    assert "配信を停止しました" in sms.opt_out_confirmation("Acme", "ja")


def test_help_reply_is_in_the_callers_language():
    assert "ARRÊT" in sms.help_text("Acme", "fr")


def test_english_confirmations_are_unchanged_without_a_language():
    assert "START" in messaging.opt_out_confirmation("Bright Smile Dental")
    assert "Do-Not-Call" in sms.opt_out_confirmation("Acme")


# ------------------------------------------------------------- disclosure and human request


def test_disclosure_is_checked_in_the_call_language():
    assert data_policy.ai_disclosure_compliant("Hola, soy tu asistente virtual", required=True, language="es")
    assert not data_policy.ai_disclosure_compliant("Hola, soy Ana", required=True, language="es")


def test_an_english_greeting_does_not_disclose_for_a_spanish_call():
    assert not data_policy.ai_disclosure_compliant("Hello, this is Ana", required=True, language="es")


def test_a_term_inside_another_word_does_not_count():
    # "ia" is a Spanish AI term, but it must not match inside "familia".
    assert not data_policy.ai_disclosure_compliant("Hola, mi familia", required=True, language="es")


def test_disclosure_for_a_language_without_phrases_cannot_be_proven():
    assert data_policy.ai_disclosure_compliant("Namaste, main assistant hoon", required=True, language="ta") is False


def test_english_disclosure_is_unchanged_without_a_language():
    assert data_policy.ai_disclosure_compliant("Hello, this is Alex.", required=True) is False
    assert data_policy.ai_disclosure_compliant("Hello, our AI assistant.", required=True) is True


def test_want_a_person_phrases_per_language():
    assert wants_human("Quiero hablar con una persona, por favor", "es")
    assert wants_human("我要找人工", "zh")
    assert not wants_human("Quiero hablar con una persona", "fr")


# ------------------------------------------------------------- the enable gate


def test_enabling_a_language_without_phrases_is_refused(enablement_store):
    with pytest.raises(LanguageNotReadyError) as exc:
        enable_language("ta", path=enablement_store)
    assert exc.value.code == "ta"
    assert "opt_out_words" in exc.value.missing
    assert enabled_languages(enablement_store) == frozenset()


def test_enabling_a_ready_language_is_recorded_and_can_be_disabled(enablement_store):
    assert enable_language("es-MX", path=enablement_store) == "es"
    assert "es" in enabled_languages(enablement_store)
    disable_language("es", path=enablement_store)
    assert "es" not in enabled_languages(enablement_store)


def test_an_agent_cannot_be_configured_in_a_language_without_phrases():
    with pytest.raises(LanguageNotReadyError):
        resolve_language_config("ta")
    with pytest.raises(ValueError, match="not ready"):
        build_language_policy(languages=["en-US", "ta"])


def test_an_agent_can_be_configured_in_a_ready_language():
    assert resolve_language_config("ko").code == "ko"
    policy = build_language_policy(languages=["en-US", "ko"])
    assert policy.allows("ko")


# ------------------------------------------------------------- HTTP routes


async def test_catalog_route_shows_readiness_and_enabled_state(client, viewer_a, enablement_store):
    headers = await auth_headers(client, viewer_a)
    rows = (await client.get("/api/agents/languages?q=tamil", headers=headers)).json()["languages"]
    assert rows[0]["code"] == "ta"
    assert rows[0]["phrases_ready"] is False
    assert "human_request" in rows[0]["missing_phrases"]
    assert rows[0]["enabled"] is False


async def test_enable_route_refuses_a_language_without_phrases(client, owner_a, enablement_store):
    headers = await auth_headers(client, owner_a)
    resp = await client.post("/api/agents/languages/ta/enable", headers=headers)
    assert resp.status_code == 409
    detail = resp.json()["detail"]
    assert detail["code"] == "language_not_ready"
    assert "human_request" in detail["missing"]
    assert enabled_languages(enablement_store) == frozenset()


async def test_enable_and_disable_routes_for_a_ready_language(client, owner_a, enablement_store):
    headers = await auth_headers(client, owner_a)
    resp = await client.post("/api/agents/languages/es/enable", headers=headers)
    assert resp.status_code == 200, resp.text
    assert resp.json() == {"code": "es", "enabled": True, "phrases_ready": True, "missing_phrases": []}
    listing = (await client.get("/api/agents/languages?q=spanish", headers=headers)).json()["languages"]
    assert listing[0]["enabled"] is True
    resp = await client.delete("/api/agents/languages/es/enable", headers=headers)
    assert resp.status_code == 200 and resp.json()["enabled"] is False


async def test_enable_route_requires_update_permission(client, viewer_a, enablement_store):
    headers = await auth_headers(client, viewer_a)
    resp = await client.post("/api/agents/languages/es/enable", headers=headers)
    assert resp.status_code == 403
