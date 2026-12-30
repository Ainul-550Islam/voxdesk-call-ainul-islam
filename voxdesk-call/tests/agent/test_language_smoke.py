# File: tests/agent/test_language_smoke.py — L4: the round-trip script, without a network
"""`scripts/language_smoke.py` is only useful if it cannot lie.

The script's whole value is that a locale is *heard* rather than *configured*, so
the tests here are mostly about the ways a checker can produce a false green:

* **no credentials → exit 2, never 0.** "Nothing ran" and "everything passed" must
  not share an exit code, or CI turns an empty API key into a green build;
* **matrix mode says `ROUTABLE`, not `MATCHED`.** Configuration checks are not
  audio;
* **a provider that fails is a status, not a traceback** — and a status that is
  not `MATCHED`;
* **an empty transcript is a mismatch with recall 0**, not a pass;
* **audio that the STT engine cannot read is named** (`UNSUPPORTED_AUDIO_FORMAT`)
  instead of being sent anyway and blamed on accuracy.

The four HTTP adapters are exercised against `httpx.MockTransport`, so the request
each one builds — URL, headers, SSML, body — is asserted without a socket. That is
the only way to see those code paths here: no provider credential exists in this
environment, so `--live` can never run for real (see the report's "not verified").
"""

from __future__ import annotations

import json

import httpx
import pytest

from app.core.i18n import LANGUAGES
from scripts import language_smoke as smoke

# --------------------------------------------------------------- fakes ---


class EchoTts:
    """Says exactly what it is given, as WAV."""

    name = "elevenlabs"

    def __init__(self, *, mime: str = "audio/mpeg", audio: bytes = b"RIFFfake") -> None:
        self.mime = mime
        self.audio = audio
        self.calls: list[dict] = []

    async def synthesise(self, *, model, voice, language, text):
        self.calls.append(
            {"model": model, "voice": voice, "language": language, "text": text}
        )
        return self.audio, self.mime


class ScriptedStt:
    """Returns a fixed transcript, or raises."""

    name = "deepgram"

    def __init__(self, transcript: str = "", *, error: Exception | None = None) -> None:
        self.transcript = transcript
        self.error = error
        self.calls: list[dict] = []

    async def transcribe(self, *, model, language, audio, mime):
        self.calls.append({"model": model, "language": language, "mime": mime, "size": len(audio)})
        if self.error is not None:
            raise self.error
        return self.transcript


class NoNetworkStt:
    """Fails the test if anyone tries to transcribe."""

    name = "deepgram"

    async def transcribe(self, **kwargs):  # pragma: no cover - must not be reached
        raise AssertionError("a locale without credentials must not transcribe")


def _env(**overrides) -> dict[str, str]:
    base = {
        "ELEVENLABS_API_KEY": "el-test",
        "DEEPGRAM_API_KEY": "dg-test",
        "AZURE_SPEECH_KEY": "az-test",
        "AZURE_SPEECH_REGION": "southeastasia",
    }
    base.update(overrides)
    return {key: value for key, value in base.items() if value}


# --------------------------------------------------------- the comparison ---


def test_normalisation_removes_punctuation_including_the_bengali_danda():
    assert smoke.normalise("আমি বাতিল করতে চাই।") == smoke.normalise("আমি বাতিল করতে চাই")
    assert smoke.normalise("  Hello,   WORLD!  ") == "hello world"
    assert smoke.normalise(None) == ""


def test_recall_is_a_multiset_over_the_expected_words():
    assert smoke.word_recall("I am calling about my appointment", "i am calling about my appointment") == 1.0
    assert smoke.word_recall("one two three four", "one two") == 0.5
    assert smoke.word_recall("one two", "one two three four five six") == 1.0
    # Repetition cannot inflate the score, and a repeated expected word is not
    # satisfied by hearing it once.
    assert smoke.word_recall("one two", "one two") == 1.0
    assert smoke.word_recall("one one", "one") == 0.5
    assert smoke.word_recall("one two", "") == 0.0


def test_verdict_never_turns_silence_into_a_match():
    phrase = "Hola, llamo por mi cita"
    assert smoke.verdict(phrase, "hola llamo por mi cita") == smoke.MATCHED
    assert smoke.verdict(phrase, "") == smoke.MISMATCH
    assert smoke.verdict(phrase, "hello i would like a pizza") == smoke.MISMATCH
    assert smoke.verdict(phrase, "hola", threshold=0.2) == smoke.MATCHED


# ------------------------------------------------------- the fixture table ---


def test_every_locale_in_the_catalog_has_a_fixture_phrase():
    assert smoke.missing_phrases(LANGUAGES) == []


def test_no_phrase_exists_for_a_locale_the_catalog_does_not_have():
    assert set(smoke.PHRASES) <= set(LANGUAGES)


def test_an_unknown_locale_is_reported_rather_than_silently_skipped():
    assert smoke.missing_phrases(["xx-YY"]) == ["xx-YY"]


# -------------------------------------------------------- the catalog half ---


def test_the_shipped_catalog_has_no_problems():
    assert smoke.catalog_problems() == []


def test_a_model_that_does_not_document_the_language_is_a_problem(monkeypatch):
    monkeypatch.setattr(smoke, "model_covers", lambda *args, **kwargs: False)
    problems = smoke.catalog_problems(["bn-BD"])
    assert any("does not document bn" in problem for problem in problems)


def test_an_unknown_locale_in_the_catalog_check_is_named():
    problems = smoke.catalog_problems(["xx-YY"])
    assert problems == ["xx-YY: not in app/core/languages.json"]


async def test_matrix_mode_is_routable_not_matched():
    report = await smoke.run_smoke(["bn-BD", "en-US"], live=False, env={})

    assert [result.status for result in report.locales] == [smoke.ROUTABLE, smoke.ROUTABLE]
    assert report.summary()["verified"] == 0  # nothing was heard
    assert report.mode == "matrix"
    assert report.exit_code() == 0


async def test_matrix_mode_exit_code_is_one_when_the_catalog_is_broken(monkeypatch):
    monkeypatch.setattr(smoke, "model_covers", lambda *args, **kwargs: False)
    report = await smoke.run_smoke(["bn-BD"], live=False, env={})

    assert report.locales[0].status == smoke.CATALOG_BROKEN
    assert report.exit_code() == 1


# ----------------------------------------------------------- credentials ---


def test_missing_credentials_names_the_variable():
    assert smoke.missing_credentials("tts", "elevenlabs", {}) == ("ELEVENLABS_API_KEY",)
    assert smoke.missing_credentials("tts", "elevenlabs", _env()) == ()
    assert set(smoke.missing_credentials("stt", "azure", {"AZURE_SPEECH_KEY": "x"})) == {
        "AZURE_SPEECH_REGION"
    }


def test_env_view_reads_settings_then_the_environment(monkeypatch):
    class FakeSettings:
        elevenlabs_api_key = "from-settings"
        deepgram_api_key = ""
        azure_speech_key = ""
        azure_speech_region = ""

    monkeypatch.setenv("DEEPGRAM_API_KEY", "from-env")
    view = smoke.env_view(FakeSettings())

    assert view["ELEVENLABS_API_KEY"] == "from-settings"
    assert view["DEEPGRAM_API_KEY"] == "from-env"
    assert "AZURE_SPEECH_KEY" not in view


def test_adapters_are_only_built_for_configured_providers():
    synth = smoke.build_synthesisers({"ELEVENLABS_API_KEY": "x"})
    trans = smoke.build_transcribers({"DEEPGRAM_API_KEY": "y"})

    assert set(synth) == {"elevenlabs"}
    assert set(trans) == {"deepgram"}
    assert smoke.build_synthesisers({}) == {}


# ------------------------------------------------------------ the live half ---


async def test_a_clean_round_trip_is_matched_and_exits_zero():
    tts, stt = EchoTts(), ScriptedStt("hello i am calling about my appointment")
    report = await smoke.run_smoke(
        ["en-US"],
        live=True,
        env=_env(),
        synthesisers={"elevenlabs": tts},
        transcribers={"deepgram": stt},
        default_voice="21m00Tcm4TlvDq8ikWAM",
    )

    result = report.locales[0]
    assert result.status == smoke.MATCHED
    assert result.recall == 1.0
    assert result.audio_bytes == len(b"RIFFfake")
    assert report.exit_code() == 0
    # The locale's own voice and model were used, not a default.
    assert tts.calls[0]["voice"] == "21m00Tcm4TlvDq8ikWAM"
    assert tts.calls[0]["model"] == "eleven_flash_v2"
    assert stt.calls[0]["language"] == "en-US"
    assert stt.calls[0]["mime"] == "audio/mpeg"


async def test_bengali_round_trip_uses_the_azure_voice():
    phrase = smoke.phrase_for("bn-BD")
    tts = EchoTts(mime="audio/wav")
    stt = ScriptedStt(phrase)
    report = await smoke.run_smoke(
        ["bn-BD"],
        live=True,
        env=_env(),
        synthesisers={"azure": tts},
        transcribers={"deepgram": stt},
    )

    assert report.locales[0].status == smoke.MATCHED
    assert tts.calls[0]["voice"] == "bn-BD-NabanitaNeural"
    assert stt.calls[0]["language"] == "bn"
    assert stt.calls[0]["mime"] == "audio/wav"


async def test_a_half_heard_sentence_is_a_mismatch_and_exits_one():
    report = await smoke.run_smoke(
        ["en-US"],
        live=True,
        env=_env(),
        synthesisers={"elevenlabs": EchoTts()},
        transcribers={"deepgram": ScriptedStt("hello")},
        default_voice="voice",
    )

    result = report.locales[0]
    assert result.status == smoke.MISMATCH
    assert result.recall < smoke.DEFAULT_THRESHOLD
    assert report.exit_code() == 1


async def test_a_transcription_failure_is_a_status_not_a_traceback():
    report = await smoke.run_smoke(
        ["en-US"],
        live=True,
        env=_env(),
        synthesisers={"elevenlabs": EchoTts()},
        transcribers={"deepgram": ScriptedStt(error=ValueError("boom"))},
        default_voice="voice",
    )

    result = report.locales[0]
    assert result.status == smoke.STT_FAILED
    assert "ValueError" in result.detail
    assert report.exit_code() == 1


async def test_silent_audio_from_the_synthesiser_is_a_failure():
    report = await smoke.run_smoke(
        ["en-US"],
        live=True,
        env=_env(),
        synthesisers={"elevenlabs": EchoTts(audio=b"")},
        transcribers={"deepgram": ScriptedStt("anything")},
        default_voice="voice",
    )

    assert report.locales[0].status == smoke.TTS_FAILED
    assert "no audio" in report.locales[0].detail


async def test_no_credentials_exits_two_and_never_zero():
    report = await smoke.run_smoke(
        ["bn-BD", "en-US"],
        live=True,
        env={},
        synthesisers={},
        transcribers={"deepgram": NoNetworkStt()},
    )

    assert {result.status for result in report.locales} == {smoke.NOT_CONFIGURED}
    assert report.summary()["verified"] == 0
    assert report.exit_code() == 2
    # Every missing name is reported, so an operator can fix it in one pass.
    assert "AZURE_SPEECH_KEY" in report.locales[0].missing
    assert "ELEVENLABS_API_KEY" in report.locales[1].missing


async def test_an_engine_with_no_adapter_is_unsupported_not_substituted(monkeypatch):
    monkeypatch.setattr(
        smoke,
        "stt_options",
        lambda code: {"provider": "soniox", "model": "stt-rt-v3", "language": "bn"},
    )
    report = await smoke.run_smoke(
        ["bn-BD"],
        live=True,
        env=_env(),
        synthesisers={"azure": EchoTts(mime="audio/wav")},
        transcribers={"deepgram": ScriptedStt("x")},
    )

    assert report.locales[0].status == smoke.UNSUPPORTED_PROVIDER
    assert "soniox" in report.locales[0].detail


async def test_mp3_cannot_be_sent_to_an_engine_that_only_reads_wav(monkeypatch):
    """ElevenLabs MP3 + Azure STT is refused, not sent and blamed on accuracy."""
    monkeypatch.setattr(
        smoke,
        "stt_options",
        lambda code: {"provider": "azure", "model": "default", "language": "en-US"},
    )
    report = await smoke.run_smoke(
        ["en-US"],
        live=True,
        env=_env(),
        synthesisers={"elevenlabs": EchoTts(mime="audio/mpeg")},
        transcribers={"azure": ScriptedStt("x")},
        default_voice="voice",
    )

    result = report.locales[0]
    assert result.status == smoke.UNSUPPORTED_AUDIO_FORMAT
    assert "audio/mpeg" in result.detail
    assert result.audio_bytes == 0


async def test_an_elevenlabs_locale_without_a_voice_says_so(monkeypatch):
    monkeypatch.setattr(
        smoke,
        "tts_options",
        lambda code: {"provider": "elevenlabs", "model": "eleven_flash_v2", "language": "en",
                      "voice": None, "fallbacks": []},
    )
    report = await smoke.run_smoke(
        ["en-US"],
        live=True,
        env=_env(),
        synthesisers={"elevenlabs": EchoTts()},
        transcribers={"deepgram": ScriptedStt("x")},
        default_voice="",
    )

    result = report.locales[0]
    assert result.status == smoke.NOT_CONFIGURED
    assert "ELEVENLABS_VOICE_ID" in result.missing


async def test_the_default_voice_is_named_in_the_detail():
    """An English default voice speaking Spanish is a finding worth printing."""
    report = await smoke.run_smoke(
        ["es-MX"],
        live=True,
        env=_env(),
        synthesisers={"elevenlabs": EchoTts()},
        transcribers={"deepgram": ScriptedStt(smoke.phrase_for("es-MX"))},
        default_voice="21m00Tcm4TlvDq8ikWAM",
    )

    result = report.locales[0]
    assert result.status == smoke.MATCHED
    assert "deployment default voice" in result.detail


async def test_a_locale_with_no_phrase_is_not_run_and_says_why(monkeypatch):
    monkeypatch.setitem(smoke.PHRASES, "en-US", "")
    report = await smoke.run_smoke(
        ["en-US"],
        live=True,
        env=_env(),
        synthesisers={"elevenlabs": EchoTts()},
        transcribers={"deepgram": ScriptedStt("x")},
    )

    result = report.locales[0]
    assert result.status == smoke.CATALOG_BROKEN
    assert "no fixture phrase" in result.detail


# ------------------------------------------------------------- the report ---


async def test_the_json_report_is_machine_readable_and_carries_no_secrets():
    report = await smoke.run_smoke(
        ["en-US"],
        live=True,
        env=_env(),
        synthesisers={"elevenlabs": EchoTts()},
        transcribers={"deepgram": ScriptedStt("hello i am calling about my appointment")},
        default_voice="voice",
    )
    payload = json.loads(json.dumps(report.as_dict()))

    assert payload["schema"] == smoke.REPORT_SCHEMA
    assert payload["mode"] == "live"
    assert payload["summary"]["verified"] == 1
    assert payload["locales"][0]["stt"]["model"] == "nova-3"
    dumped = json.dumps(payload)
    for secret in ("el-test", "dg-test", "az-test"):
        assert secret not in dumped


async def test_the_table_shows_the_status_and_the_transcript():
    report = await smoke.run_smoke(
        ["en-US"],
        live=True,
        env=_env(),
        synthesisers={"elevenlabs": EchoTts()},
        transcribers={"deepgram": ScriptedStt("hello")},
        default_voice="voice",
    )
    table = smoke.render_table(report)

    assert "en-US" in table
    assert smoke.MISMATCH in table
    assert "hello" in table


# ------------------------------------------------------- the HTTP adapters ---


def _client(handler) -> httpx.AsyncClient:
    return httpx.AsyncClient(transport=httpx.MockTransport(handler))


async def test_elevenlabs_request_shape_and_response():
    seen: dict = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["url"] = str(request.url)
        seen["key"] = request.headers["xi-api-key"]
        seen["body"] = json.loads(request.content)
        return httpx.Response(200, content=b"ID3mp3")

    async with _client(handler) as client:
        adapter = smoke.ElevenLabsTts("secret", client=client)
        audio, mime = await adapter.synthesise(
            model="eleven_flash_v2_5", voice="voice-1", language="es", text="Hola"
        )

    assert audio == b"ID3mp3"
    assert mime == "audio/mpeg"
    assert seen["url"] == "https://api.elevenlabs.io/v1/text-to-speech/voice-1"
    assert seen["key"] == "secret"
    assert seen["body"] == {"text": "Hola", "model_id": "eleven_flash_v2_5", "language_code": "es"}


async def test_azure_tts_sends_ssml_with_the_voice_and_escapes_the_text():
    seen: dict = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["url"] = str(request.url)
        seen["key"] = request.headers["Ocp-Apim-Subscription-Key"]
        seen["format"] = request.headers["X-Microsoft-OutputFormat"]
        seen["ssml"] = request.content.decode("utf-8")
        return httpx.Response(200, content=b"RIFFwav")

    async with _client(handler) as client:
        adapter = smoke.AzureTts("azkey", "southeastasia", client=client)
        audio, mime = await adapter.synthesise(
            model="bn-BD-NabanitaNeural",
            voice="bn-BD-NabanitaNeural",
            language="bn-BD",
            text="kaj & kotha",
        )

    assert mime == "audio/wav"
    assert audio == b"RIFFwav"
    assert seen["url"].startswith("https://southeastasia.tts.speech.microsoft.com/")
    assert seen["key"] == "azkey"
    assert seen["format"] == "riff-16khz-16bit-mono-pcm"
    assert '<voice name="bn-BD-NabanitaNeural">' in seen["ssml"]
    assert "kaj &amp; kotha" in seen["ssml"]
    assert 'xml:lang="bn-BD"' in seen["ssml"]


async def test_deepgram_request_shape_and_transcript_extraction():
    seen: dict = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["params"] = dict(request.url.params)
        seen["auth"] = request.headers["Authorization"]
        seen["type"] = request.headers["Content-Type"]
        seen["size"] = len(request.content)
        return httpx.Response(
            200,
            json={
                "results": {
                    "channels": [{"alternatives": [{"transcript": "আমি বাতিল করতে চাই"}]}]
                }
            },
        )

    async with _client(handler) as client:
        adapter = smoke.DeepgramStt("dgkey", client=client)
        text = await adapter.transcribe(
            model="nova-3", language="bn", audio=b"RIFFwav", mime="audio/wav"
        )

    assert text == "আমি বাতিল করতে চাই"
    assert seen["params"]["model"] == "nova-3"
    assert seen["params"]["language"] == "bn"
    assert seen["params"]["smart_format"] == "true"
    assert seen["auth"] == "Token dgkey"
    assert seen["type"] == "audio/wav"
    assert seen["size"] == 7


async def test_a_deepgram_response_without_a_transcript_raises():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"results": {"channels": []}})

    async with _client(handler) as client:
        adapter = smoke.DeepgramStt("dgkey", client=client)
        with pytest.raises(ValueError):
            await adapter.transcribe(
                model="nova-3", language="bn", audio=b"x", mime="audio/wav"
            )


async def test_azure_stt_reads_display_text_and_treats_no_match_as_silence():
    def handler(request: httpx.Request) -> httpx.Response:
        assert dict(request.url.params)["format"] == "simple"
        return httpx.Response(200, json={"RecognitionStatus": "Success", "DisplayText": "hola"})

    async with _client(handler) as client:
        adapter = smoke.AzureStt("azkey", "southeastasia", client=client)
        assert await adapter.transcribe(
            model="default", language="es-MX", audio=b"RIFF", mime="audio/wav"
        ) == "hola"

    def quiet(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"RecognitionStatus": "NoMatch"})

    async with _client(quiet) as client:
        adapter = smoke.AzureStt("azkey", "southeastasia", client=client)
        assert await adapter.transcribe(
            model="default", language="es-MX", audio=b"RIFF", mime="audio/wav"
        ) == ""


async def test_an_http_error_from_a_provider_reaches_the_locale_as_a_status():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(401, json={"error": "bad key"})

    async with _client(handler) as client:
        adapter = smoke.ElevenLabsTts("secret", client=client)
        report = await smoke.run_smoke(
            ["en-US"],
            live=True,
            env=_env(),
            synthesisers={"elevenlabs": adapter},
            transcribers={"deepgram": ScriptedStt("x")},
            default_voice="voice",
        )

    result = report.locales[0]
    assert result.status == smoke.TTS_FAILED
    assert "HTTPStatusError" in result.detail
    assert "bad key" not in result.detail  # no response body in the report
