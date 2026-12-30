"""P31: language catalog, routing, round-trip status, and refusal of unsupported languages.

What these tests prove:

* the language list comes from the providers' published lists (100+ distinct languages);
* a call is routed only to a provider that lists the language AND is selectable;
* an unsupported language is refused before any provider is touched;
* a language is ``tested`` only after a passing round trip, otherwise ``untested``.

The only fakes are the two network-boundary callables (synthesize and transcribe). Routing,
catalog, status storage and the HTTP routes are the real code.
"""

from __future__ import annotations

import pytest

from app.agent.language import resolve_language_config
from app.core.i18n import get_profile
from app.services import language_catalog_service as catalog
from app.services import language_roundtrip_service as roundtrip
from app.services.language_catalog_service import (
    NoSelectableProviderError,
    UnsupportedLanguageError,
    route_language,
)
from tests.conftest import auth_headers

pytestmark = pytest.mark.asyncio

ALL = lambda category, provider: True  # noqa: E731 - every provider configured


@pytest.fixture()
def store(tmp_path, monkeypatch):
    """Round-trip results go to a temp file, never the repository."""
    path = tmp_path / "language_roundtrip.json"
    monkeypatch.setattr(catalog, "ROUNDTRIP_STORE_PATH", path)
    return path


# ------------------------------------------------------------------ catalog data


def test_catalog_has_at_least_100_distinct_languages():
    assert len(catalog.supported_base_languages()) >= 100


def test_every_catalog_language_has_an_english_name():
    missing = sorted(catalog.supported_base_languages() - set(catalog.LANGUAGE_NAMES))
    assert missing == []


def test_every_provider_entry_names_its_official_source():
    cat = catalog.load_catalog()
    assert cat.providers, "catalog is empty"
    for key, pl in cat.providers.items():
        assert pl.source.strip(), f"{key} has no source"


def test_provider_aliases_fold_to_one_language():
    assert catalog.normalise_language("iw") == "he"
    assert catalog.normalise_language("cmn-CN") == "zh"
    assert catalog.normalise_language("fil-PH") == "tl"
    assert catalog.normalise_language("en-GB") == "en"
    assert catalog.normalise_language("hi_IN") == "hi"


def test_empty_code_is_refused():
    with pytest.raises(UnsupportedLanguageError):
        catalog.normalise_language("  ")


# ------------------------------------------------------------------ routing


def test_route_uses_the_first_selectable_listed_provider():
    route = route_language("hi", selectable=ALL)
    assert route.stt_provider == "deepgram"
    assert route.tts_provider == "elevenlabs"


def test_route_never_picks_a_provider_that_does_not_list_the_language():
    for code in sorted(catalog.supported_base_languages()):
        try:
            route = route_language(code, selectable=ALL)
        except UnsupportedLanguageError:
            continue  # refused is also correct; the point is no unlisted provider is chosen
        assert route.stt_provider in catalog.providers_listing(code, "stt"), code
        assert route.tts_provider in catalog.providers_listing(code, "tts"), code


def test_unselectable_provider_is_skipped_for_the_next_listed_one():
    route = route_language("hi", selectable=lambda c, p: p != "deepgram")
    assert route.stt_provider == "assemblyai"


def test_no_selectable_provider_is_an_error_not_a_guess():
    with pytest.raises(NoSelectableProviderError):
        route_language("hi", selectable=lambda c, p: False)


def test_a_broken_selectability_check_counts_as_unselectable():
    def boom(category, provider):
        raise RuntimeError("registry broke")

    with pytest.raises(NoSelectableProviderError):
        route_language("hi", selectable=boom)


def test_unknown_language_is_refused_and_no_provider_is_asked():
    asked: list[tuple[str, str]] = []

    def spy(category, provider):
        asked.append((category, provider))
        return True

    for code in ("tlh", "xx"):
        with pytest.raises(UnsupportedLanguageError):
            route_language(code, selectable=spy)
    assert asked == []


def test_stt_only_language_cannot_be_routed_for_speech_out():
    # Bhojpuri is listed for speech-to-text by Azure and Google, but no TTS provider lists it.
    assert catalog.providers_listing("bho", "tts") == []
    with pytest.raises(NoSelectableProviderError, match="text-to-speech"):
        route_language("bho", selectable=ALL)


def test_status_is_untested_until_a_round_trip_passes(store):
    assert catalog.language_status("hi", results={}) == "untested"
    passing = {"k": {"code": "hi", "passed": True}}
    assert catalog.language_status("hi", results=passing) == "tested"
    failing = {"k": {"code": "hi", "passed": False}}
    assert catalog.language_status("hi", results=failing) == "untested"


# ------------------------------------------------------- the agent config path


def test_resolve_language_config_refuses_an_unlisted_language():
    with pytest.raises(UnsupportedLanguageError):
        resolve_language_config("tlh")


def test_agent_allowlist_accepts_a_catalog_language_outside_the_13_locales():
    from app.agent.language import build_language_policy

    policy = build_language_policy(languages=["en-US", "ko"])
    assert policy.allows("ko") is True
    assert policy.allows("tlh") is False


def test_agent_allowlist_still_refuses_an_unlisted_language():
    from app.agent.language import build_language_policy

    with pytest.raises(ValueError, match="unsupported codes"):
        build_language_policy(languages=["en-US", "tlh"])


def test_korean_is_not_silently_spoken_as_english():
    # Before P31, any code outside the 13 fixed profiles fell back to en-US.
    assert get_profile("ko").code == "ko"
    prof = resolve_language_config("ko")
    assert prof.code == "ko"
    assert prof.stt_language == "ko"


# ------------------------------------------------------- round-trip check


def test_similarity_ignores_case_and_punctuation():
    assert roundtrip.similarity("Hello, world.", "hello world") == 1.0


def test_similarity_rejects_unrelated_speech():
    assert roundtrip.similarity("Your appointment is confirmed.", "bonjour le monde") < roundtrip.PASS_THRESHOLD


async def test_round_trip_passes_and_is_recorded(store):
    text = roundtrip.sample_sentence("en")

    async def synth(t, code, provider):
        assert t == text and code == "en" and provider == "elevenlabs"
        return b"\x00\x01" * 800

    async def transcribe(audio, code, provider):
        assert audio and code == "en" and provider == "deepgram"
        return text

    result = await roundtrip.run_language_check(
        "en", selectable=ALL, synthesize=synth, transcribe=transcribe, store_path=store
    )
    assert result.passed is True and result.score == 1.0
    stored = catalog.load_roundtrip_results(store)
    assert any(r["code"] == "en" and r["passed"] for r in stored.values())
    rows = {r["code"]: r for r in catalog.language_entries(selectable=ALL, results=stored)}
    assert rows["en"]["status"] == "tested"
    assert rows["hi"]["status"] == "untested"


async def test_garbled_transcript_fails_and_stays_untested(store):
    async def synth(t, code, provider):
        return b"\x00\x01" * 800

    async def transcribe(audio, code, provider):
        return "completely different words"

    result = await roundtrip.run_language_check(
        "en", selectable=ALL, synthesize=synth, transcribe=transcribe, store_path=store
    )
    assert result.passed is False
    rows = {r["code"]: r for r in catalog.language_entries(selectable=ALL, results=catalog.load_roundtrip_results(store))}
    assert rows["en"]["status"] == "untested"


async def test_unroutable_language_never_reaches_a_provider(store):
    touched: list[str] = []

    async def synth(t, code, provider):
        touched.append("synth")
        return b"\x00"

    async def transcribe(audio, code, provider):
        touched.append("stt")
        return ""

    with pytest.raises(UnsupportedLanguageError):
        await roundtrip.run_language_check(
            "tlh", selectable=ALL, synthesize=synth, transcribe=transcribe, store_path=store
        )
    assert touched == []


async def test_language_without_a_sample_sentence_is_refused_not_guessed(store):
    with pytest.raises(roundtrip.NoSampleSentenceError):
        await roundtrip.run_language_check("ta", selectable=ALL, store_path=store)


def test_language_entries_report_counts_and_search(store):
    rows = catalog.language_entries(query="korean", selectable=ALL, results={})
    assert [r["code"] for r in rows] == ["ko"]
    assert rows[0]["routable"] is True
    assert rows[0]["status"] == "untested"


# ------------------------------------------------------- HTTP routes


async def test_catalog_route_lists_languages_with_status(client, viewer_a, store):
    headers = await auth_headers(client, viewer_a)
    resp = await client.get("/api/agents/languages", headers=headers)
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["distinct_languages"] >= 100
    assert body["tested_count"] + body["untested_count"] == len(body["languages"])
    assert {p["category"] for p in body["providers"]} == {"stt", "tts"}
    assert all(row["status"] in {"tested", "untested"} for row in body["languages"])


async def test_catalog_route_search_filters_by_name(client, viewer_a):
    headers = await auth_headers(client, viewer_a)
    body = (await client.get("/api/agents/languages?q=korean", headers=headers)).json()
    assert [row["code"] for row in body["languages"]] == ["ko"]


async def test_catalog_route_requires_authentication(client):
    resp = await client.get("/api/agents/languages")
    assert resp.status_code in {401, 403}


async def test_roundtrip_route_records_a_pass(client, owner_a, store, monkeypatch):
    monkeypatch.setattr(catalog, "_default_selectable", lambda category, provider: True)
    text = roundtrip.sample_sentence("en")

    async def fake_synth(t, code, provider):
        return b"\x00\x01" * 800

    async def fake_transcribe(audio, code, provider):
        return text

    monkeypatch.setattr(roundtrip, "default_synthesize", fake_synth)
    monkeypatch.setattr(roundtrip, "default_transcribe", fake_transcribe)
    monkeypatch.setattr(catalog, "ROUNDTRIP_STORE_PATH", store)
    headers = await auth_headers(client, owner_a)
    resp = await client.post("/api/agents/languages/en/roundtrip", headers=headers)
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["passed"] is True and body["status"] == "tested"
    listing = (await client.get("/api/agents/languages?q=english", headers=headers)).json()
    assert listing["languages"][0]["status"] == "tested"


async def test_roundtrip_route_refuses_an_unlisted_language(client, owner_a, store, monkeypatch):
    monkeypatch.setattr(catalog, "ROUNDTRIP_STORE_PATH", store)
    headers = await auth_headers(client, owner_a)
    resp = await client.post("/api/agents/languages/tlh/roundtrip", headers=headers)
    assert resp.status_code == 422


async def test_roundtrip_route_says_409_when_no_provider_is_configured(client, owner_a, store, monkeypatch):
    monkeypatch.setattr(catalog, "_default_selectable", lambda category, provider: False)
    monkeypatch.setattr(catalog, "ROUNDTRIP_STORE_PATH", store)
    headers = await auth_headers(client, owner_a)
    resp = await client.post("/api/agents/languages/en/roundtrip", headers=headers)
    assert resp.status_code == 409
    assert "no configured" in resp.json()["detail"]


async def test_roundtrip_route_reports_a_provider_failure_as_502_not_a_pass(client, owner_a, store, monkeypatch):
    monkeypatch.setattr(catalog, "_default_selectable", lambda category, provider: True)
    monkeypatch.setattr(catalog, "ROUNDTRIP_STORE_PATH", store)

    async def broken(t, code, provider):
        raise ConnectionError("provider unreachable")

    monkeypatch.setattr(roundtrip, "default_synthesize", broken)
    headers = await auth_headers(client, owner_a)
    resp = await client.post("/api/agents/languages/en/roundtrip", headers=headers)
    assert resp.status_code == 502
    detail = resp.json()["detail"]
    assert detail["code"] == "round_trip_provider_error"
    assert detail["error"] == "ConnectionError"
    assert "provider unreachable" not in resp.text  # the raw provider message is not echoed
    assert catalog.load_roundtrip_results(store) == {}
