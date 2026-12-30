"""Offline P32 safety-catalog and pre-LLM opt-out tests."""
from __future__ import annotations

from pathlib import Path

import pytest
from pipecat.frames.frames import TranscriptionFrame, TTSSpeakFrame
from pipecat.processors.frame_processor import FrameDirection

from app.agent.live_voice_controls import SafetyPhraseGate
from app.core.data_policy import ai_disclosure_compliant, ai_disclosure_present
from app.core.safety_phrases import (
    LanguageNotReadyError,
    SafetyPhraseError,
    contains_complaint,
    contains_human_request,
    get_safety_phrases,
    is_language_ready,
    keyword_action,
    load_safety_phrases,
    localized_reply,
    normalize_keyword,
)
from app.services import language_catalog_service as catalog


def test_default_catalog_contains_complete_required_fields() -> None:
    phrases = load_safety_phrases()
    assert phrases
    for code, record in phrases.items():
        assert record.ai_disclosure.strip(), code
        assert record.opt_out_words, code
        assert record.human_request, code
        assert record.complaint, code
        assert record.opt_out_confirmation.strip(), code
        assert record.opt_out_failed.strip(), code
        assert record.opt_in_confirmation.strip(), code
        assert record.help_reply.strip(), code
        assert record.sample_sentence.strip(), code


def test_every_catalog_entry_supports_its_own_safety_contract() -> None:
    """Exercise matching and replies for every localized record, not just YAML shape."""
    for code, record in load_safety_phrases().items():
        assert is_language_ready(code), code
        assert ai_disclosure_present(record.ai_disclosure, language=code), code
        assert ai_disclosure_present(record.sample_sentence, language=code), code
        assert contains_human_request(record.human_request[0], code), code
        assert contains_complaint(record.complaint[0], code), code
        for command in record.opt_out_words:
            assert keyword_action(command, code) == "opt_out", (code, command)
        for kind in ("opt_out", "opt_in", "help"):
            assert "Acme" in localized_reply(code, kind, "Acme"), (code, kind)
        assert localized_reply(code, "opt_out_failed", "Acme").strip(), code


def test_phrase_codes_come_from_the_language_catalog() -> None:
    known_codes = {row["code"] for row in catalog.language_catalog()["languages"]}
    for code in load_safety_phrases():
        assert code in known_codes or code.split("-", 1)[0] in known_codes, code


def test_regional_and_unknown_language_readiness() -> None:
    assert is_language_ready("en-US")
    assert is_language_ready("es-MX")
    assert is_language_ready("bn-BD")
    assert not is_language_ready("xx-YY")
    assert not is_language_ready("es-XX")
    assert not is_language_ready("ast")
    assert get_safety_phrases("es-MX").source_code == "es"
    with pytest.raises(LanguageNotReadyError, match="cannot be enabled"):
        get_safety_phrases("es-XX")


def test_incomplete_yaml_is_rejected(tmp_path: Path) -> None:
    path = tmp_path / "phrases.yaml"
    path.write_text(
        "languages:\n  xx:\n    ai_disclosure: 'AI'\n",
        encoding="utf-8",
    )
    with pytest.raises(SafetyPhraseError, match="missing safety fields"):
        load_safety_phrases(path)


@pytest.mark.parametrize(
    ("language", "command"),
    [
        ("en-US", "STOP"),
        ("es-MX", "PARAR"),
        ("fr-FR", "ARRÊTER"),
        ("de-DE", "abbestellen"),
        ("pt-BR", "parar"),
        ("it-IT", "fermati"),
        ("nl-NL", "stoppen"),
        ("hi-IN", "रुकें"),
        ("ar-AE", "توقف"),
        ("bn-BD", "স্টপ"),
    ],
)
def test_localized_complete_opt_out_commands(language: str, command: str) -> None:
    assert keyword_action(command, language) == "opt_out"


def test_opt_out_requires_a_complete_command_not_a_sentence() -> None:
    assert keyword_action("please stop by at 3", "en-US") is None
    assert keyword_action("I want to stop by the shop", "en-US") is None
    assert keyword_action("", "en-US") is None


def test_multiword_opt_out_commands_require_the_complete_command() -> None:
    """Behavioral contract only; this is not linguistic approval of the copy."""
    checked = 0
    for code in ("kk", "ky", "tg"):
        record = get_safety_phrases(code)
        commands = [word for word in record.opt_out_words if len(word.split()) > 1]
        assert commands, code
        for command in commands:
            assert keyword_action(command, code) == "opt_out", (code, command)
            assert keyword_action(f"please {command} now", code) is None, (code, command)
            checked += 1
    assert checked > 0


def test_localized_command_groups_do_not_overlap() -> None:
    """An ambiguous command must never silently select a different action."""
    for code, record in load_safety_phrases().items():
        groups = {
            action: {normalize_keyword(word) for word in words}
            for action, words in (
                ("opt_out", record.opt_out_words),
                ("opt_in", record.opt_in_words),
                ("help", record.help_words),
            )
        }
        for left, right in (("opt_out", "opt_in"), ("opt_out", "help"), ("opt_in", "help")):
            overlap = groups[left] & groups[right]
            assert not overlap, (code, left, right, sorted(overlap))


def test_localized_replies_and_disclosure_checks() -> None:
    spanish = localized_reply("es-MX", "opt_out", "Acme")
    assert "Acme" in spanish
    assert "baja" in spanish
    bengali = localized_reply("bn-BD", "opt_out", "Acme")
    assert "Acme" in bengali
    assert "আনসাবস্ক্রাইব" in bengali
    bengali_failure = localized_reply("bn-BD", "opt_out_failed", "Acme")
    assert "পারিনি" in bengali_failure

    assert ai_disclosure_present("Hello, this is our virtual assistant.", language="en-US")
    assert ai_disclosure_present("Estás hablando con un asistente de IA.", language="es-MX")
    assert ai_disclosure_present("আপনি একটি এআই সহায়কের সঙ্গে কথা বলছেন।", language="bn-BD")
    assert not ai_disclosure_present("Hello, this is Alex.", language="en-US")
    assert ai_disclosure_compliant("Hello, this is Alex.", required=False, language="en-US")
    assert not ai_disclosure_compliant("Hello, this is Alex.", required=True, language="en-US")


def test_human_request_and_complaint_phrases_are_searchable() -> None:
    assert contains_human_request("Quiero hablar con una persona", "es-MX")
    assert contains_complaint("Quiero presentar una queja", "es-MX")
    assert contains_human_request("আমি একজন ব্যক্তির সঙ্গে কথা বলতে চাই", "bn-BD")
    assert not contains_human_request("Hello, how are you?", "en-US")


def test_language_without_safety_phrases_cannot_be_enabled(monkeypatch) -> None:
    def provider_route_must_not_run(*args, **kwargs):
        raise AssertionError("safety refusal must happen before provider routing")

    monkeypatch.setattr(catalog, "route_for_language", provider_route_must_not_run)
    with pytest.raises(catalog.LanguageRoutingError, match="safety phrases"):
        catalog.require_language_enableable("ast")


def test_ready_language_can_pass_the_safety_gate_with_a_valid_route(monkeypatch) -> None:
    monkeypatch.setattr(
        catalog,
        "route_for_language",
        lambda code, require_configured=False: {
            "language": "en",
            "requested_code": "en-US",
            "stt": [],
            "tts": [],
            "available_stt": [],
            "available_tts": [],
            "routeable": True,
        },
    )
    decision = catalog.require_language_enableable("en-US")
    assert decision["enableable"] is True
    assert decision["safety"]["ai_disclosure"]


@pytest.mark.asyncio
async def test_voice_opt_out_is_consumed_before_llm_and_replied_locally(monkeypatch) -> None:
    calls: list[str] = []

    async def opt_out(reason: str = "") -> dict:
        calls.append(reason)
        return {"ok": True}

    gate = SafetyPhraseGate("es-MX", on_opt_out=opt_out, business="Acme")
    emitted = []

    async def capture(frame, direction):
        emitted.append(frame)

    monkeypatch.setattr(gate, "push_frame", capture)
    frame = TranscriptionFrame(text="PARAR", user_id="caller", timestamp="now")
    await gate.process_frame(frame, FrameDirection.DOWNSTREAM)

    assert calls == ["localized_safety_phrase"]
    assert len(emitted) == 1
    assert isinstance(emitted[0], TTSSpeakFrame)
    assert "Acme" in emitted[0].text
    assert frame not in emitted


@pytest.mark.asyncio
async def test_voice_opt_out_without_dnc_callback_fails_closed(monkeypatch) -> None:
    gate = SafetyPhraseGate("en-US")
    emitted = []

    async def capture(frame, direction):
        emitted.append(frame)

    monkeypatch.setattr(gate, "push_frame", capture)
    frame = TranscriptionFrame(text="STOP", user_id="caller", timestamp="now")
    await gate.process_frame(frame, FrameDirection.DOWNSTREAM)
    assert emitted == []
    assert gate.last_action["persisted"] is False


@pytest.mark.asyncio
async def test_voice_opt_out_failure_uses_localized_failure_reply(monkeypatch) -> None:
    async def fail_opt_out(reason: str = "") -> dict:
        raise RuntimeError("DNC unavailable")

    gate = SafetyPhraseGate("bn-BD", on_opt_out=fail_opt_out, business="Acme")
    emitted = []

    async def capture(frame, direction):
        emitted.append(frame)

    monkeypatch.setattr(gate, "push_frame", capture)
    frame = TranscriptionFrame(text="স্টপ", user_id="caller", timestamp="now")
    await gate.process_frame(frame, FrameDirection.DOWNSTREAM)

    assert gate.last_action == {
        "action": "opt_out",
        "persisted": False,
        "error": "RuntimeError",
    }
    assert len(emitted) == 1
    assert isinstance(emitted[0], TTSSpeakFrame)
    assert "পারিনি" in emitted[0].text
    assert frame not in emitted
