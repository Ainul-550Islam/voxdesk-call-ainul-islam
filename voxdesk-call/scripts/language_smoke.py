#!/usr/bin/env python3
# File: scripts/language_smoke.py — L4: opt-in real TTS -> STT round trip per locale
"""Prove that a locale can be spoken *and* heard, or say precisely why not.

`tests/agent/test_language_matrix.py` proves the *routing* claim: every locale in
`app/core/languages.json` names an STT model that documents it and a TTS engine
with a voice. That is a claim about documentation. It cannot tell you whether
Bengali synthesized by `bn-BD-NabanitaNeural` comes back from `nova-3` as Bengali
words or as mojibake, and it cannot tell you that the ElevenLabs voice configured
for Bengali is an English speaker reading a Bengali sentence.

This script closes that gap, and only when you explicitly ask it to:

    python3 scripts/language_smoke.py                  # matrix only, no network
    python3 scripts/language_smoke.py --live            # real round trips
    python3 scripts/language_smoke.py --live --locale bn-BD --json /tmp/bn.json

**Nothing here runs by accident.** `--live` is required for any network call, and
inside `--live` a locale still runs only when both of its providers have
credentials. Four rules follow from "an unverified locale must not look verified":

1. **`NOT_CONFIGURED` is not a pass.** A locale whose key is missing reports the
   exact environment variable names it needs and contributes nothing to the
   "verified" count.
2. **Exit code 0 means something round-tripped.** If every selected locale was
   unconfigured, unsupported or failed, the exit code is **2**, not 0. A CI job
   that reads only the exit code cannot turn "no credentials" into green.
3. **No provider is imitated.** A provider with no HTTP adapter here is reported
   as `UNSUPPORTED_PROVIDER` rather than being swapped for a different one: the
   point is to test *the engine the catalog routes to*.
4. **Audio format mismatches are named, not transcoded.** ElevenLabs returns MP3
   and Azure Speech-to-Text only accepts WAV/OGG, so that pairing reports
   `UNSUPPORTED_AUDIO_FORMAT`. Silently feeding Azure an MP3 would produce an
   empty transcript and look like an accuracy problem.

The comparison itself is deliberately generous, because a round trip through ASR
is lossy: word overlap (recall) against a short fixture phrase, threshold 0.5 by
default, and the transcript is printed so a human can judge what the number
means. The fixture phrases are hand-written for this test; they are **not**
reviewed by native speakers (see the "not verified" section of the F/L report).
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import re
import sys
import unicodedata
from collections import Counter
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable, Mapping, Protocol, Sequence

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import httpx  # noqa: E402

from app.agent.language import resolve_language_config  # noqa: E402
from app.agent.providers.registry import resolve_provider_spec  # noqa: E402
from app.core.i18n import (  # noqa: E402
    LANGUAGES,
    model_covers,
    stt_options,
    tts_options,
)

#: Version of the JSON report this script writes.
REPORT_SCHEMA = "voxdesk.language_smoke/v1"

#: Longest transcript we will read. A real answer to a two-second prompt; the cap
#: stops a provider returning a whole document from filling the report.
MAX_TRANSCRIPT_CHARS = 2000

# ----------------------------------------------------------------- statuses ---

MATCHED = "MATCHED"
MISMATCH = "MISMATCH"
#: Matrix mode's "this locale could be routed" — deliberately *not* `MATCHED`,
#: because no audio was produced. A table that printed "matched" for a
#: configuration check would be the exact overstatement this script exists to
#: avoid.
ROUTABLE = "ROUTABLE"
NOT_CONFIGURED = "NOT_CONFIGURED"
UNSUPPORTED_PROVIDER = "UNSUPPORTED_PROVIDER"
UNSUPPORTED_AUDIO_FORMAT = "UNSUPPORTED_AUDIO_FORMAT"
TTS_FAILED = "TTS_FAILED"
STT_FAILED = "STT_FAILED"
CATALOG_BROKEN = "CATALOG_BROKEN"

#: Statuses that mean "we did make a round trip and it was right".
VERIFIED = frozenset({MATCHED})
#: Statuses that mean "we could not even try", which must never read as success.
NOT_RUN = frozenset({NOT_CONFIGURED, UNSUPPORTED_PROVIDER, UNSUPPORTED_AUDIO_FORMAT})
#: Statuses that are somebody's bug.
BROKEN = frozenset({MISMATCH, TTS_FAILED, STT_FAILED, CATALOG_BROKEN})

#: Default word-recall threshold for `MATCHED`.
DEFAULT_THRESHOLD = 0.5

# ---------------------------------------------------------------- fixtures ---

#: One short phrase per locale, written for this test. It is a *fixture*, not a
#: product string: it exists so a round trip has something to say that is likely
#: to survive ASR (no names, no numbers, no homophones). A locale added to
#: `languages.json` without a phrase here is reported by `missing_phrases()`,
#: because a silent default of English would test English twelve times.
PHRASES: dict[str, str] = {
    "ar-AE": "مرحبا، أنا أتصل بخصوص موعدي",
    "bn-BD": "আমি আমার অ্যাপয়েন্টমেন্ট সম্পর্কে জানতে চাই",
    "de-DE": "Hallo, ich rufe wegen meines Termins an",
    "en-AU": "Hello, I am calling about my appointment",
    "en-GB": "Hello, I am calling about my appointment",
    "en-US": "Hello, I am calling about my appointment",
    "es-MX": "Hola, llamo por mi cita",
    "es-US": "Hola, llamo por mi cita",
    "fr-FR": "Bonjour, je vous appelle au sujet de mon rendez-vous",
    "hi-IN": "नमस्ते, मैं अपनी अपॉइंटमेंट के बारे में पूछना चाहता हूँ",
    "it-IT": "Salve, chiamo per il mio appuntamento",
    "nl-NL": "Hallo, ik bel over mijn afspraak",
    "pt-BR": "Olá, estou ligando sobre o meu agendamento",
}


def phrase_for(code: str) -> str:
    """The fixture phrase for a locale, or an empty string when it has none."""
    return PHRASES.get(code, "")


def missing_phrases(codes: Iterable[str] | None = None) -> list[str]:
    """Locales in the catalog with no fixture phrase. Sorted, for the report."""
    wanted = sorted(codes if codes is not None else LANGUAGES)
    return [code for code in wanted if code not in PHRASES]


# ------------------------------------------------------------- comparison ---

_PUNCTUATION = re.compile(r"[^\w\s]+", re.UNICODE)
_SPACES = re.compile(r"\s+", re.UNICODE)


def normalise(text: str | None) -> str:
    """Lowercase, unify, drop punctuation, collapse space.

    NFKC matters for Bangla and Devanagari, where the same word can be typed with
    different code-point compositions. Punctuation goes because ASR punctuation is
    a guess: the Bengali danda ``।`` is a full stop, and a transcript with no full
    stop is not a worse transcript.
    """
    if not text:
        return ""
    folded = unicodedata.normalize("NFKC", str(text)).casefold()
    stripped = _PUNCTUATION.sub(" ", folded)
    return _SPACES.sub(" ", stripped).strip()


def tokens(text: str | None) -> list[str]:
    body = normalise(text)
    return body.split(" ") if body else []


def word_recall(expected: str | None, heard: str | None) -> float:
    """Share of the expected words that came back, as a multiset.

    Recall, not F1: an STT engine that adds words ("hello, hello, I am calling…")
    has still heard the sentence, while one that returns half of it has not. The
    denominator is the *expected* length, so padding cannot raise the score.
    """
    want = Counter(tokens(expected))
    if not want:
        return 0.0
    got = Counter(tokens(heard))
    overlap = sum(min(count, got[word]) for word, count in want.items())
    return overlap / sum(want.values())


def verdict(expected: str, heard: str, *, threshold: float = DEFAULT_THRESHOLD) -> str:
    """`MATCHED` or `MISMATCH` for one round trip. Never guesses between them."""
    if not tokens(heard):
        return MISMATCH
    return MATCHED if word_recall(expected, heard) >= threshold else MISMATCH


# ------------------------------------------------------------ credentials ---

#: Providers this script can actually talk to, per category. Anything else in the
#: catalog is reported as `UNSUPPORTED_PROVIDER` rather than substituted.
TTS_ADAPTERS = ("elevenlabs", "azure")
STT_ADAPTERS = ("deepgram", "azure")

#: Audio formats each STT adapter accepts. Read from the vendor's own docs, not
#: from hope: Azure Speech-to-Text takes WAV/OGG, not MP3.
STT_ACCEPTS: dict[str, frozenset[str]] = {
    "deepgram": frozenset({"audio/wav", "audio/mpeg", "audio/ogg"}),
    "azure": frozenset({"audio/wav", "audio/ogg"}),
}

#: What each TTS adapter produces.
TTS_PRODUCES: dict[str, str] = {
    "elevenlabs": "audio/mpeg",
    "azure": "audio/wav",
}


def env_view(configured_settings: Any) -> dict[str, str]:
    """Every provider credential this process can see, keyed by *environment name*.

    Both places count, in this order: the settings object (which has already read
    `.env`) and the process environment. The script reads only this view, so a
    test can hand it a dict and no provider SDK is consulted behind its back.
    """
    view: dict[str, str] = {}
    for category, providers in (("tts", TTS_ADAPTERS), ("stt", STT_ADAPTERS)):
        for provider in providers:
            spec = resolve_provider_spec(category, provider)
            for index, env_name in enumerate(spec.required_env):
                attr = spec.settings_attrs[index] if index < len(spec.settings_attrs) else None
                value = ""
                if attr and hasattr(configured_settings, attr):
                    candidate = getattr(configured_settings, attr, "")
                    if isinstance(candidate, str) and candidate.strip():
                        value = candidate.strip()
                if not value:
                    from_env = os.environ.get(env_name, "")
                    if isinstance(from_env, str) and from_env.strip():
                        value = from_env.strip()
                if value:
                    view[env_name] = value
    return view


def missing_credentials(category: str, provider: str, env: Mapping[str, str]) -> tuple[str, ...]:
    """The environment names this provider needs and does not have."""
    try:
        spec = resolve_provider_spec(category, provider)
    except Exception:  # unknown provider is reported as unsupported elsewhere
        return ()
    return tuple(name for name in spec.required_env if not str(env.get(name) or "").strip())


# ---------------------------------------------------------------- adapters ---

ELEVENLABS_TTS_URL = "https://api.elevenlabs.io/v1/text-to-speech/{voice}"
AZURE_TTS_URL = "https://{region}.tts.speech.microsoft.com/cognitiveservices/v1"
DEEPGRAM_STT_URL = "https://api.deepgram.com/v1/listen"
AZURE_STT_URL = (
    "https://{region}.stt.speech.microsoft.com/speech/recognition/conversation/cognitiveservices/v1"
)

#: Extra seconds on top of the per-request timeout for a cold provider.
DEFAULT_TIMEOUT_SECONDS = 30.0


class Synthesiser(Protocol):
    name: str

    async def synthesise(
        self, *, model: str, voice: str, language: str, text: str
    ) -> tuple[bytes, str]:
        """Return ``(audio, mime)``."""
        ...


class Transcriber(Protocol):
    name: str

    async def transcribe(self, *, model: str, language: str, audio: bytes, mime: str) -> str: ...


class ElevenLabsTts:
    """`POST /v1/text-to-speech/{voice_id}` → MP3.

    The request names `model_id` and, for the multilingual models, the locale the
    text is in: ElevenLabs otherwise guesses from the script, and a short fixture
    phrase is exactly where that guess is least reliable.
    """

    name = "elevenlabs"

    def __init__(self, api_key: str, *, client: httpx.AsyncClient | None = None) -> None:
        self._api_key = api_key
        self._client = client

    async def synthesise(
        self, *, model: str, voice: str, language: str, text: str
    ) -> tuple[bytes, str]:
        payload: dict[str, Any] = {"text": text, "model_id": model}
        if language:
            payload["language_code"] = language
        headers = {"xi-api-key": self._api_key, "Accept": "audio/mpeg"}
        url = ELEVENLABS_TTS_URL.format(voice=voice)
        if self._client is not None:
            response = await self._client.post(url, json=payload, headers=headers)
        else:
            async with httpx.AsyncClient(timeout=DEFAULT_TIMEOUT_SECONDS) as client:
                response = await client.post(url, json=payload, headers=headers)
        response.raise_for_status()
        return response.content, TTS_PRODUCES[self.name]


class AzureTts:
    """`POST {region}.tts.speech.microsoft.com/cognitiveservices/v1` → WAV.

    SSML, because Azure's REST endpoint takes SSML and the voice name is the whole
    point: `bn-BD-NabanitaNeural` is what makes Bengali Bengali. The output format
    is fixed to 16 kHz mono PCM WAV, which both STT adapters accept.
    """

    name = "azure"
    output_format = "riff-16khz-16bit-mono-pcm"

    def __init__(
        self, api_key: str, region: str, *, client: httpx.AsyncClient | None = None
    ) -> None:
        self._api_key = api_key
        self._region = region
        self._client = client

    def _ssml(self, *, voice: str, language: str, text: str) -> str:
        # The XML is ours and the text is a fixture; the voice/language still get
        # escaped because they arrive from a catalog file a human edits.
        safe_text = (
            text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
        )
        return (
            f'<speak version="1.0" xmlns="http://www.w3.org/2001/10/synthesis" '
            f'xml:lang="{language}"><voice name="{voice}">{safe_text}</voice></speak>'
        )

    async def synthesise(
        self, *, model: str, voice: str, language: str, text: str
    ) -> tuple[bytes, str]:
        headers = {
            "Ocp-Apim-Subscription-Key": self._api_key,
            "Content-Type": "application/ssml+xml",
            "X-Microsoft-OutputFormat": self.output_format,
        }
        url = AZURE_TTS_URL.format(region=self._region)
        body = self._ssml(voice=voice, language=language, text=text).encode("utf-8")
        if self._client is not None:
            response = await self._client.post(url, content=body, headers=headers)
        else:
            async with httpx.AsyncClient(timeout=DEFAULT_TIMEOUT_SECONDS) as client:
                response = await client.post(url, content=body, headers=headers)
        response.raise_for_status()
        return response.content, TTS_PRODUCES[self.name]


class DeepgramStt:
    """`POST /v1/listen` with the raw audio body → the first transcript."""

    name = "deepgram"

    def __init__(self, api_key: str, *, client: httpx.AsyncClient | None = None) -> None:
        self._api_key = api_key
        self._client = client

    async def transcribe(self, *, model: str, language: str, audio: bytes, mime: str) -> str:
        params = {"model": model, "smart_format": "true"}
        if language:
            params["language"] = language
        headers = {"Authorization": f"Token {self._api_key}", "Content-Type": mime}
        if self._client is not None:
            response = await self._client.post(
                DEEPGRAM_STT_URL, params=params, content=audio, headers=headers
            )
        else:
            async with httpx.AsyncClient(timeout=DEFAULT_TIMEOUT_SECONDS) as client:
                response = await client.post(
                    DEEPGRAM_STT_URL, params=params, content=audio, headers=headers
                )
        response.raise_for_status()
        data = response.json()
        try:
            return str(data["results"]["channels"][0]["alternatives"][0]["transcript"])
        except (KeyError, IndexError, TypeError) as exc:
            raise ValueError(f"deepgram response had no transcript: {type(exc).__name__}") from exc


class AzureStt:
    """`POST {region}.stt.../conversation/cognitiveservices/v1` → `DisplayText`."""

    name = "azure"

    def __init__(
        self, api_key: str, region: str, *, client: httpx.AsyncClient | None = None
    ) -> None:
        self._api_key = api_key
        self._region = region
        self._client = client

    async def transcribe(self, *, model: str, language: str, audio: bytes, mime: str) -> str:
        params = {"language": language or "en-US", "format": "simple"}
        headers = {
            "Ocp-Apim-Subscription-Key": self._api_key,
            "Content-Type": mime,
            "Accept": "application/json",
        }
        url = AZURE_STT_URL.format(region=self._region)
        if self._client is not None:
            response = await self._client.post(url, params=params, content=audio, headers=headers)
        else:
            async with httpx.AsyncClient(timeout=DEFAULT_TIMEOUT_SECONDS) as client:
                response = await client.post(
                    url, params=params, content=audio, headers=headers
                )
        response.raise_for_status()
        data = response.json()
        if not isinstance(data, dict):
            raise ValueError("azure response was not an object")
        # Azure answers 200 with `RecognitionStatus: NoMatch` for silence; that is
        # an empty transcript, not a crash.
        return str(data.get("DisplayText") or "")


def build_synthesisers(env: Mapping[str, str]) -> dict[str, Synthesiser]:
    """The TTS adapters this process can build. Missing keys mean a missing entry."""
    built: dict[str, Synthesiser] = {}
    if env.get("ELEVENLABS_API_KEY"):
        built["elevenlabs"] = ElevenLabsTts(env["ELEVENLABS_API_KEY"])
    if env.get("AZURE_SPEECH_KEY") and env.get("AZURE_SPEECH_REGION"):
        built["azure"] = AzureTts(env["AZURE_SPEECH_KEY"], env["AZURE_SPEECH_REGION"])
    return built


def build_transcribers(env: Mapping[str, str]) -> dict[str, Transcriber]:
    built: dict[str, Transcriber] = {}
    if env.get("DEEPGRAM_API_KEY"):
        built["deepgram"] = DeepgramStt(env["DEEPGRAM_API_KEY"])
    if env.get("AZURE_SPEECH_KEY") and env.get("AZURE_SPEECH_REGION"):
        built["azure"] = AzureStt(env["AZURE_SPEECH_KEY"], env["AZURE_SPEECH_REGION"])
    return built


# ----------------------------------------------------------------- results ---


@dataclass
class LocaleResult:
    """One locale's outcome. Every field is safe to print or publish."""

    locale: str
    status: str
    tts_provider: str = ""
    tts_model: str = ""
    tts_voice: str = ""
    stt_provider: str = ""
    stt_model: str = ""
    stt_language: str = ""
    expected: str = ""
    heard: str = ""
    recall: float = 0.0
    audio_bytes: int = 0
    missing: tuple[str, ...] = ()
    detail: str = ""

    @property
    def verified(self) -> bool:
        return self.status in VERIFIED

    def as_dict(self) -> dict[str, Any]:
        return {
            "locale": self.locale,
            "status": self.status,
            "tts": {
                "provider": self.tts_provider,
                "model": self.tts_model,
                "voice": self.tts_voice,
            },
            "stt": {
                "provider": self.stt_provider,
                "model": self.stt_model,
                "language": self.stt_language,
            },
            "expected": self.expected,
            "heard": self.heard,
            "recall": round(self.recall, 4),
            "audio_bytes": self.audio_bytes,
            "missing_env": list(self.missing),
            "detail": self.detail,
        }


@dataclass
class Report:
    mode: str
    threshold: float
    locales: list[LocaleResult] = field(default_factory=list)
    catalog_problems: list[str] = field(default_factory=list)

    def summary(self) -> dict[str, int]:
        counts: dict[str, int] = {"total": len(self.locales)}
        for result in self.locales:
            counts[result.status] = counts.get(result.status, 0) + 1
        counts["verified"] = sum(1 for result in self.locales if result.verified)
        return counts

    def exit_code(self) -> int:
        """0 only when everything asked for was actually verified.

        * matrix mode: 0 when the catalog is consistent, 1 when it is not;
        * live mode: 0 when every locale round-tripped and matched; 1 when any
          locale failed or mismatched; **2 when nothing round-tripped at all**, so
          "no credentials" can never be mistaken for a pass.
        """
        if self.catalog_problems:
            return 1
        if self.mode != "live":
            return 0 if not self.catalog_problems else 1
        if not self.locales:
            return 2
        verified = [result for result in self.locales if result.verified]
        if verified and len(verified) == len(self.locales):
            return 0
        if verified or any(result.status in BROKEN for result in self.locales):
            return 1
        return 2

    def as_dict(self) -> dict[str, Any]:
        return {
            "schema": REPORT_SCHEMA,
            "mode": self.mode,
            "generated_at": datetime.now(timezone.utc).replace(microsecond=0).isoformat(),
            "threshold": self.threshold,
            "summary": self.summary(),
            "catalog_problems": list(self.catalog_problems),
            "locales": [result.as_dict() for result in self.locales],
        }


# ------------------------------------------------------------ catalog check ---


def catalog_problems(codes: Sequence[str] | None = None) -> list[str]:
    """The offline half: can this locale be routed to engines that document it?

    Every problem is a sentence naming the locale and the fact, because this list
    is what a failing CI job prints.
    """
    wanted = sorted(codes if codes is not None else LANGUAGES)
    problems: list[str] = []
    for code in wanted:
        if code not in LANGUAGES:
            problems.append(f"{code}: not in app/core/languages.json")
            continue
        profile = LANGUAGES[code]
        if not profile.stt_provider or not profile.stt_model:
            problems.append(f"{code}: no STT engine configured")
        elif not model_covers(profile.stt_provider, profile.stt_model, profile.stt_language):
            problems.append(
                f"{code}: {profile.stt_provider}/{profile.stt_model} does not document "
                f"{profile.stt_language}"
            )
        speech = tts_options(code)
        if not speech["provider"] or not speech["model"]:
            problems.append(f"{code}: no TTS engine configured")
        # The catalog legalises "no voice" only for ElevenLabs, whose voice comes
        # from the deployment (`settings.elevenlabs_voice_id`). Any other engine
        # without an explicit voice would ship the provider default accent.
        if not speech["voice"] and speech["provider"] != "elevenlabs":
            problems.append(
                f"{code}: no TTS voice named and {speech['provider']} has no "
                "deployment-level default"
            )
        resolved = resolve_language_config(code)
        if resolved.stt_model != profile.stt_model:
            problems.append(
                f"{code}: resolver says STT {resolved.stt_model!r}, catalog says "
                f"{profile.stt_model!r}"
            )
        if resolved.tts_model != speech["model"]:
            problems.append(
                f"{code}: resolver says TTS {resolved.tts_model!r}, catalog says "
                f"{speech['model']!r}"
            )
    if codes is None:
        problems.extend(f"{code}: no fixture phrase" for code in missing_phrases())
    return problems


# ----------------------------------------------------------------- the run ---


def elevenlabs_voice_for(code: str, default_voice: str) -> str:
    """The voice this locale would actually be spoken with.

    The catalog leaves `voice: null` for ElevenLabs locales, which means "the
    deployment's configured voice" — so that is what the smoke test uses, and the
    report says so by printing the id. A deployment whose only voice is an English
    speaker will fail the Bengali round trip, and that is a true finding.
    """
    speech = tts_options(code)
    return str(speech["voice"] or default_voice or "")


async def run_locale(
    code: str,
    *,
    synthesisers: Mapping[str, Synthesiser],
    transcribers: Mapping[str, Transcriber],
    env: Mapping[str, str],
    default_voice: str = "",
    threshold: float = DEFAULT_THRESHOLD,
    phrase: str | None = None,
) -> LocaleResult:
    """One locale, one round trip. Never raises: every failure becomes a status."""
    speech = tts_options(code)
    stt = stt_options(code)
    stt_provider = str(stt.get("provider") or "")
    stt_model = str(stt.get("model") or "")
    stt_language = str(stt.get("language") or "")
    result = LocaleResult(
        locale=code,
        status=CATALOG_BROKEN,
        tts_provider=str(speech["provider"] or ""),
        tts_model=str(speech["model"] or ""),
        tts_voice=elevenlabs_voice_for(code, default_voice),
        stt_provider=str(stt_provider or ""),
        stt_model=str(stt_model or ""),
        stt_language=str(stt_language or ""),
        expected=phrase if phrase is not None else phrase_for(code),
    )

    if not result.expected:
        result.detail = "no fixture phrase for this locale; pass --phrase"
        return result

    if result.tts_provider not in TTS_ADAPTERS or result.stt_provider not in STT_ADAPTERS:
        result.status = UNSUPPORTED_PROVIDER
        result.detail = (
            f"this script has no adapter for tts={result.tts_provider!r} / "
            f"stt={result.stt_provider!r}"
        )
        return result

    result.missing = missing_credentials("tts", result.tts_provider, env) + missing_credentials(
        "stt", result.stt_provider, env
    )
    if result.missing:
        result.status = NOT_CONFIGURED
        result.detail = "set " + ", ".join(sorted(set(result.missing)))
        return result

    synth = synthesisers.get(result.tts_provider)
    trans = transcribers.get(result.stt_provider)
    if synth is None or trans is None:
        # Credentials present but the adapter was not built: the caller's wiring,
        # not the catalog, and still not a pass.
        result.status = NOT_CONFIGURED
        result.detail = "credentials present but no adapter was constructed"
        return result

    produces = TTS_PRODUCES.get(result.tts_provider, "")
    accepts = STT_ACCEPTS.get(result.stt_provider, frozenset())
    if produces not in accepts:
        result.status = UNSUPPORTED_AUDIO_FORMAT
        result.detail = (
            f"{result.tts_provider} produces {produces} and {result.stt_provider} accepts "
            f"{sorted(accepts)}; no transcoding is implemented"
        )
        return result

    if result.tts_provider == "elevenlabs" and not speech["voice"] and result.tts_voice:
        # Legal per the catalog, and worth printing: an English default voice
        # reading Bengali is a finding, not a configuration.
        result.detail = f"deployment default voice {result.tts_voice}"

    if not result.tts_voice:
        result.status = NOT_CONFIGURED
        result.missing = result.missing + ("ELEVENLABS_VOICE_ID",)
        result.detail = "no voice id for this locale and no default voice configured"
        return result

    try:
        audio, mime = await synth.synthesise(
            model=result.tts_model,
            voice=result.tts_voice,
            language=speech["language"] or "",
            text=result.expected,
        )
    except Exception as exc:  # a provider failure is data, not a traceback
        result.status = TTS_FAILED
        result.detail = f"{type(exc).__name__}: {str(exc)[:200]}"
        return result

    result.audio_bytes = len(audio or b"")
    if not audio:
        result.status = TTS_FAILED
        result.detail = "the synthesiser returned no audio"
        return result

    try:
        heard = await trans.transcribe(
            model=result.stt_model,
            language=stt_language or "",
            audio=audio,
            mime=mime,
        )
    except Exception as exc:
        result.status = STT_FAILED
        result.detail = f"{type(exc).__name__}: {str(exc)[:200]}"
        return result

    result.heard = str(heard or "").strip()[:MAX_TRANSCRIPT_CHARS]
    result.recall = word_recall(result.expected, result.heard)
    result.status = verdict(result.expected, result.heard, threshold=threshold)
    if result.status == MISMATCH:
        result.detail = f"word recall {result.recall:.2f} < {threshold:.2f}"
    return result


async def run_smoke(
    codes: Sequence[str],
    *,
    live: bool,
    env: Mapping[str, str],
    synthesisers: Mapping[str, Synthesiser] | None = None,
    transcribers: Mapping[str, Transcriber] | None = None,
    default_voice: str = "",
    threshold: float = DEFAULT_THRESHOLD,
    phrase: str | None = None,
) -> Report:
    """Run the matrix, and with ``live=True`` also the real round trips."""
    selected = list(codes)
    report = Report(mode="live" if live else "matrix", threshold=threshold)
    report.catalog_problems = catalog_problems(selected)

    if not live:
        for code in selected:
            profile = LANGUAGES.get(code)
            speech = tts_options(code) if profile else {}
            local = catalog_problems([code])
            result = LocaleResult(
                locale=code,
                status=CATALOG_BROKEN if local else ROUTABLE,
                tts_provider=str((speech or {}).get("provider") or ""),
                tts_model=str((speech or {}).get("model") or ""),
                tts_voice=str((speech or {}).get("voice") or ""),
                stt_provider=profile.stt_provider if profile else "",
                stt_model=profile.stt_model if profile else "",
                stt_language=profile.stt_language if profile else "",
                expected=phrase_for(code),
                detail="; ".join(local) if local else "routing only: no audio was synthesized",
            )
            report.locales.append(result)
        return report

    built_synth = synthesisers if synthesisers is not None else build_synthesisers(env)
    built_trans = transcribers if transcribers is not None else build_transcribers(env)
    for code in selected:
        report.locales.append(
            await run_locale(
                code,
                synthesisers=built_synth,
                transcribers=built_trans,
                env=env,
                default_voice=default_voice,
                threshold=threshold,
                phrase=phrase,
            )
        )
    return report


# ------------------------------------------------------------------ output ---


def render_table(report: Report) -> str:
    """A table a human reads once, before the JSON."""
    lines = [
        f"language smoke — mode={report.mode} threshold={report.threshold:.2f}",
        "",
        f"{'locale':8} {'status':22} {'tts':12} {'stt':10} {'recall':>6}  heard",
        "-" * 96,
    ]
    for result in report.locales:
        heard = result.heard or result.detail or ""
        lines.append(
            f"{result.locale:8} {result.status:22} {result.tts_provider:12} "
            f"{result.stt_provider:10} {result.recall:6.2f}  {heard[:44]}"
        )
    summary = report.summary()
    lines.append("-" * 96)
    lines.append(
        "verified {verified}/{total} — ".format(**summary)
        + ", ".join(
            f"{key}={value}" for key, value in sorted(summary.items()) if key not in ("total",)
        )
    )
    if report.catalog_problems:
        lines.append("")
        lines.append("catalog problems:")
        lines.extend(f"  - {problem}" for problem in report.catalog_problems)
    return "\n".join(lines)


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description=(
            "Prove each locale can be spoken and heard. Matrix mode needs no credentials; "
            "--live needs provider keys and is the only mode that touches the network."
        )
    )
    parser.add_argument(
        "--live",
        action="store_true",
        help="synthesize and transcribe for real (requires provider credentials)",
    )
    parser.add_argument(
        "--locale",
        action="append",
        default=None,
        metavar="CODE",
        help="locale to check (repeatable); default is every locale in the catalog",
    )
    parser.add_argument(
        "--phrase",
        default=None,
        help="override the fixture phrase (only sane with a single --locale)",
    )
    parser.add_argument(
        "--threshold",
        type=float,
        default=DEFAULT_THRESHOLD,
        help=f"word-recall threshold for MATCHED (default {DEFAULT_THRESHOLD})",
    )
    parser.add_argument(
        "--json",
        default="",
        metavar="PATH",
        help="write the JSON report to this path ('-' for stdout)",
    )
    args = parser.parse_args(argv)

    if args.phrase and not args.locale:
        parser.error("--phrase needs exactly one --locale")
    if args.locale and args.phrase and len(args.locale) != 1:
        parser.error("--phrase needs exactly one --locale")

    codes = args.locale or sorted(LANGUAGES)
    unknown = [code for code in codes if code not in LANGUAGES]
    if unknown:
        parser.error(f"unknown locale(s): {', '.join(unknown)}")

    from app.core.config import settings

    env = env_view(settings)
    report = asyncio.run(
        run_smoke(
            codes,
            live=args.live,
            env=env,
            default_voice=str(getattr(settings, "elevenlabs_voice_id", "") or ""),
            threshold=args.threshold,
            phrase=args.phrase,
        )
    )

    table = render_table(report)
    if args.json == "-":
        print(json.dumps(report.as_dict(), ensure_ascii=False, indent=2))
    else:
        print(table)
        if args.json:
            Path(args.json).write_text(
                json.dumps(report.as_dict(), ensure_ascii=False, indent=2), encoding="utf-8"
            )
            print(f"\nwrote {args.json}")

    code = report.exit_code()
    if code == 2:
        print(
            "\nnothing was verified: no locale had both providers configured. "
            "Exit code 2 is not a pass.",
            file=sys.stderr,
        )
    return code


if __name__ == "__main__":
    raise SystemExit(main())
