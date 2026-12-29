"""P13 runtime wiring: tenant vocabulary reaches the STT boost list.

* `_merge_vocabulary_terms` adds the tenant's terms to the agent's boosted keywords,
  lets the agent's own spelling win, and respects the per-tenant cap.
* A provider that cannot take a boost list logs `stt.vocabulary.not_supported`
  instead of silently dropping the terms.
"""
from __future__ import annotations

import uuid
from types import SimpleNamespace

import pytest

from app.agent.providers import stt_providers
from app.agent.providers.boost_support import KEYWORD_BOOST_PROVIDERS
from app.agent.providers.registry import STT_PROVIDER_CATALOG
from app.runtime import agent_config_resolver as resolver
from app.services import vocabulary_service


class _Settings:
    pass


def _tenant(with_id: bool = True):
    return SimpleNamespace(id=uuid.uuid4() if with_id else None)


def _patch_terms(monkeypatch, terms):
    async def fake_boost_terms(session, tenant_id, *, limit=vocabulary_service.MAX_TERMS_PER_TENANT):
        return list(terms)[: max(0, limit)]

    monkeypatch.setattr(vocabulary_service, "boost_terms_for_tenant", fake_boost_terms)


@pytest.mark.asyncio
async def test_tenant_terms_are_added_to_agent_keywords(monkeypatch):
    _patch_terms(monkeypatch, [("Invisalign", 3.0), ("Dr. Patel", 2.0)])
    merged = await resolver._merge_vocabulary_terms(None, _tenant(), [("Gateway", 1.5)])
    assert merged == [("Gateway", 1.5), ("Invisalign", 3.0), ("Dr. Patel", 2.0)]


@pytest.mark.asyncio
async def test_agent_keyword_wins_over_same_spelling_case_insensitive(monkeypatch):
    _patch_terms(monkeypatch, [("invisalign", 3.0), ("Dr. Patel", 2.0)])
    merged = await resolver._merge_vocabulary_terms(None, _tenant(), [("Invisalign", 5.0)])
    assert merged == [("Invisalign", 5.0), ("Dr. Patel", 2.0)]


@pytest.mark.asyncio
async def test_merged_list_is_capped_at_tenant_limit(monkeypatch):
    many = [(f"term{i}", 1.0) for i in range(vocabulary_service.MAX_TERMS_PER_TENANT + 25)]
    _patch_terms(monkeypatch, many)
    merged = await resolver._merge_vocabulary_terms(None, _tenant(), [])
    assert len(merged) == vocabulary_service.MAX_TERMS_PER_TENANT


@pytest.mark.asyncio
async def test_no_tenant_or_unsaved_tenant_returns_agent_keywords_only(monkeypatch):
    called = []

    async def should_not_run(*a, **k):
        called.append(True)
        return [("x", 1.0)]

    monkeypatch.setattr(vocabulary_service, "boost_terms_for_tenant", should_not_run)
    base = [("Gateway", 1.5)]
    assert await resolver._merge_vocabulary_terms(None, None, base) == base
    assert await resolver._merge_vocabulary_terms(None, _tenant(with_id=False), base) == base
    assert called == []


def test_whisper_local_is_the_only_catalog_provider_without_boost():
    catalog = set(STT_PROVIDER_CATALOG)
    assert KEYWORD_BOOST_PROVIDERS <= catalog
    assert catalog - KEYWORD_BOOST_PROVIDERS == {"whisper_local"}


def test_unsupported_stt_provider_logs_skip_with_term_count(monkeypatch):
    monkeypatch.setenv("WHISPER_LOCAL_ENABLED", "1")
    events: list[tuple[str, dict]] = []

    class _Recorder:
        def info(self, event, **kw):
            events.append((event, kw))

    monkeypatch.setattr(stt_providers, "log", _Recorder())
    stt_providers.build_stt_provider(
        "whisper_local",
        boosted_keywords=[("Invisalign", 3.0), ("Dr. Patel", 2.0)],
        configured_settings=_Settings(),
    )
    assert ("stt.vocabulary.not_supported", {"provider": "whisper_local", "terms": 2}) in events


def test_empty_boost_list_does_not_log_skip(monkeypatch):
    monkeypatch.setenv("WHISPER_LOCAL_ENABLED", "1")
    events: list[tuple[str, dict]] = []

    class _Recorder:
        def info(self, event, **kw):
            events.append((event, kw))

    monkeypatch.setattr(stt_providers, "log", _Recorder())
    # With no boost terms there is nothing to skip, so no log line is expected.
    stt_providers.build_stt_provider(
        "whisper_local", boosted_keywords=[], configured_settings=_Settings()
    )
    assert not [e for e, _ in events if e == "stt.vocabulary.not_supported"]


# --- P13 wire-payload checks (the attribute checks above do not reach the wire) ---


def _fake_deepgram(monkeypatch, model):
    """Capture the Deepgram live options instead of opening a connection."""
    captured: dict = {}

    class _Options:
        def __init__(self, **kwargs):
            captured.update(kwargs)

    class _Service:
        def __init__(self, **kwargs):
            pass

    monkeypatch.setattr(stt_providers, "require_deepgram", lambda: (_Service, _Options))
    monkeypatch.setattr(
        stt_providers,
        "require_provider_configured",
        lambda *a, **k: SimpleNamespace(provider="deepgram", default_model=model),
    )
    monkeypatch.setattr(stt_providers, "get_provider_credential", lambda *a, **k: "k")
    return captured


def test_plain_terms_strip_weights_and_dedupe():
    assert stt_providers.plain_terms([("Invisalign", 3.0), ("invisalign", 2.0), ("Dr. Patel", 2)]) == [
        "Invisalign",
        "Dr. Patel",
    ]


def test_deepgram_nova3_sends_plain_keyterms_not_weighted_keywords(monkeypatch):
    captured = _fake_deepgram(monkeypatch, "nova-3")
    stt_providers.build_stt_provider(
        "deepgram", boosted_keywords=[("Invisalign", 3.0)], configured_settings=_Settings()
    )
    assert "keywords" not in captured
    assert "Invisalign" in captured["keyterm"]
    assert not any(":" in term for term in captured["keyterm"])


def test_deepgram_nova2_keeps_word_boost_keywords(monkeypatch):
    captured = _fake_deepgram(monkeypatch, "nova-2")
    stt_providers.build_stt_provider(
        "deepgram", boosted_keywords=[("Invisalign", 3.0)], configured_settings=_Settings()
    )
    assert captured["keywords"] == ["Invisalign:3"]
    assert "keyterm" not in captured


def test_soniox_context_terms_are_plain_words(monkeypatch):
    monkeypatch.setattr(
        stt_providers,
        "require_provider_configured",
        lambda *a, **k: SimpleNamespace(provider="soniox", default_model="stt-rt-v3"),
    )
    monkeypatch.setattr(stt_providers, "get_provider_credential", lambda *a, **k: "k")
    svc = stt_providers.build_stt_provider(
        "soniox", boosted_keywords=[("Invisalign", 3.0)], configured_settings=_Settings()
    )
    terms = svc.config.terms
    assert "Invisalign" in terms
    assert not any(":" in term for term in terms)


def test_assemblyai_skip_is_logged_because_terms_are_not_sent(monkeypatch):
    events: list[tuple[str, dict]] = []

    class _Recorder:
        def info(self, event, **kw):
            events.append((event, kw))

    monkeypatch.setattr(stt_providers, "log", _Recorder())
    monkeypatch.setattr(
        stt_providers,
        "require_provider_configured",
        lambda *a, **k: SimpleNamespace(provider="assemblyai", default_model="universal"),
    )
    monkeypatch.setattr(stt_providers, "get_provider_credential", lambda *a, **k: "k")
    stt_providers.build_stt_provider(
        "assemblyai", boosted_keywords=[("Invisalign", 3.0)], configured_settings=_Settings()
    )
    assert ("stt.vocabulary.not_supported", {"provider": "assemblyai", "terms": 1}) in events


def test_openai_prompt_carries_vocabulary_within_budget(monkeypatch):
    import pipecat.services.openai.stt as openai_stt

    captured: dict = {}

    class _OpenAI:
        def __init__(self, **kwargs):
            captured.update(kwargs)
            self.provider = None

    monkeypatch.setattr(openai_stt, "OpenAISTTService", _OpenAI)
    monkeypatch.setattr(
        stt_providers,
        "require_provider_configured",
        lambda *a, **k: SimpleNamespace(provider="openai_whisper", default_model="gpt-4o-transcribe"),
    )
    monkeypatch.setattr(stt_providers, "get_provider_credential", lambda *a, **k: "k")
    words = [(f"Term{i:04d}Name", 2.0) for i in range(300)]
    stt_providers.build_stt_provider("openai_whisper", boosted_keywords=words, configured_settings=_Settings())
    prompt = captured["prompt"]
    assert prompt.startswith("Term0000Name, Term0001Name")
    assert len(prompt) <= stt_providers.OPENAI_PROMPT_CHAR_BUDGET


def test_deepgram_keyterms_are_capped_at_provider_limit(monkeypatch):
    captured = _fake_deepgram(monkeypatch, "nova-3")
    words = [(f"Word{i:03d}", 2.0) for i in range(150)]
    stt_providers.build_stt_provider("deepgram", boosted_keywords=words, configured_settings=_Settings())
    assert len(captured["keyterm"]) <= stt_providers.DEEPGRAM_KEYTERM_LIMIT
