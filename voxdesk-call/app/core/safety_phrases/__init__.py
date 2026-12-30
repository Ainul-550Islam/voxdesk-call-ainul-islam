"""Per-language safety phrases (Part 7, P32).

A language cannot be enabled until it has:

* an AI disclosure sentence and the words that count as one (``ai_disclosure``, ``ai_terms``);
* opt-out words, so STOP works in that language (``opt_out_words``);
* "I want a person" phrases (``human_request``);
* a STOP and a HELP reply in that language (``opt_out_reply``, ``help_reply``).

The data is in ``phrases.yaml``. It is validated at load: a missing field, a template without
``{business}``, or an opt-out word shared by two languages is an error, so a bad file cannot
start the service. One opt-out word maps to exactly one language, so the reply language is never
ambiguous.

English STOP/START/HELP are carrier keywords. The English STOP words are also listed in the YAML
(``en``). START and HELP stay here as they always were.
"""

from __future__ import annotations

import json
import os
import re
import unicodedata
from dataclasses import dataclass
from datetime import datetime, timezone
from functools import lru_cache
from pathlib import Path
from typing import Any

import yaml

from app.services.language_catalog_service import (
    UnsupportedLanguageError,
    normalise_language,
    supported_base_languages,
)

PHRASES_PATH = Path(__file__).with_name("phrases.yaml")
ENABLEMENT_STORE_PATH = Path(
    os.environ.get(
        "LANGUAGE_ENABLEMENT_STORE",
        str(Path(__file__).resolve().parents[3] / "data" / "language_enablement.json"),
    )
)

TEXT_FIELDS = ("ai_disclosure", "opt_out_reply", "help_reply")
LIST_FIELDS = ("ai_terms", "opt_out_words", "human_request", "complaint")
ALL_FIELDS = TEXT_FIELDS + LIST_FIELDS
# Required before a language may be enabled. ``complaint`` is stored but not required.
ENABLE_REQUIRED = ("ai_disclosure", "ai_terms", "opt_out_words", "human_request", "opt_out_reply", "help_reply")

# Languages written without spaces between words. Phrases there are matched as substrings.
NO_SPACE_LANGUAGES = frozenset({"ja", "zh", "th"})

# Carrier keywords that are not language-specific. They are unchanged from the original handlers.
START_WORDS = frozenset({"start", "unstop", "yes", "subscribe", "optin"})
HELP_WORDS = frozenset({"help", "info"})


class SafetyPhraseError(ValueError):
    """The phrases file is invalid. The service must not start with it."""


class LanguageNotReadyError(ValueError):
    """The language lacks required phrases, so it cannot be enabled or used by an agent."""

    def __init__(self, code: str, missing: list[str]) -> None:
        super().__init__(
            f"language {code!r} is not ready: missing {', '.join(missing)}"
        )
        self.code = code
        self.missing = missing


@dataclass(frozen=True)
class SafetyPhrases:
    code: str
    ai_disclosure: str
    ai_terms: tuple[str, ...]
    opt_out_words: tuple[str, ...]
    human_request: tuple[str, ...]
    complaint: tuple[str, ...]
    opt_out_reply: str
    help_reply: str


def normalize_keyword(text: str | None) -> str:
    """Keep letters and combining marks in any script, lowercased; drop spaces, punctuation and digits.

    The original normaliser kept only ``a-z``, which silently dropped every non-Latin STOP word.
    """
    return "".join(ch for ch in (text or "") if unicodedata.category(ch)[0] in "LM").casefold()


def _tokens(text: str) -> list[str]:
    return [t for t in re.split(r"[\s.,;:!?¡¿()\[\]\"'«»“”„\-—–…/]+", (text or "").casefold()) if t]


def _term_in_text(term: str, text: str, language: str) -> bool:
    """AI-term match. Whole words for spaced languages, so "ia" does not match "familia"."""
    if language in NO_SPACE_LANGUAGES:
        return bool(normalize_keyword(term)) and normalize_keyword(term) in normalize_keyword(text)
    want = _tokens(term)
    have = _tokens(text)
    n = len(want)
    if n == 0 or n > len(have):
        return False
    return any(have[i : i + n] == want for i in range(len(have) - n + 1))


def _validate_entry(code: str, entry: Any, supported: frozenset[str]) -> SafetyPhrases:
    if not isinstance(entry, dict):
        raise SafetyPhraseError(f"{code}: entry must be a mapping")
    unknown = set(entry) - set(ALL_FIELDS)
    if unknown:
        raise SafetyPhraseError(f"{code}: unknown fields {sorted(unknown)}")
    missing = [f for f in ALL_FIELDS if f not in entry]
    if missing:
        raise SafetyPhraseError(f"{code}: missing fields {missing}")
    if normalise_language(code) != code or code not in supported:
        raise SafetyPhraseError(f"{code}: not a base language in the provider catalog")
    for f in TEXT_FIELDS:
        if not isinstance(entry[f], str) or not entry[f].strip():
            raise SafetyPhraseError(f"{code}.{f} must be a non-empty string")
    for f in ("opt_out_reply", "help_reply"):
        if "{business}" not in entry[f]:
            raise SafetyPhraseError(f"{code}.{f} must contain {{business}}")
    for f in LIST_FIELDS:
        values = entry[f]
        if not isinstance(values, list) or not all(isinstance(v, str) and v.strip() for v in values):
            raise SafetyPhraseError(f"{code}.{f} must be a list of non-empty strings")
        if f != "complaint" and not values:
            raise SafetyPhraseError(f"{code}.{f} must not be empty")
    return SafetyPhrases(
        code=code,
        ai_disclosure=entry["ai_disclosure"].strip(),
        ai_terms=tuple(entry["ai_terms"]),
        opt_out_words=tuple(entry["opt_out_words"]),
        human_request=tuple(entry["human_request"]),
        complaint=tuple(entry["complaint"]),
        opt_out_reply=entry["opt_out_reply"].strip(),
        help_reply=entry["help_reply"].strip(),
    )


def load_phrases(path: Path = PHRASES_PATH) -> dict[str, SafetyPhrases]:
    """Parse and validate the phrases file. Any problem raises :class:`SafetyPhraseError`."""
    raw = yaml.safe_load(Path(path).read_text(encoding="utf-8"))
    if not isinstance(raw, dict) or not raw:
        raise SafetyPhraseError("phrases file must be a non-empty mapping of language code to phrases")
    supported = supported_base_languages()
    out: dict[str, SafetyPhrases] = {}
    owner: dict[str, str] = {}
    for code, entry in raw.items():
        code = str(code)
        phrases = _validate_entry(code, entry, supported)
        out[code] = phrases
        for word in phrases.opt_out_words:
            key = normalize_keyword(word)
            if not key:
                raise SafetyPhraseError(f"{code}: opt-out word {word!r} has no letters")
            if key in owner and owner[key] != code:
                raise SafetyPhraseError(
                    f"opt-out word {word!r} is listed for both {owner[key]} and {code}"
                )
            owner[key] = code
    return out


@lru_cache(maxsize=1)
def _default_phrases() -> dict[str, SafetyPhrases]:
    return load_phrases(PHRASES_PATH)


@lru_cache(maxsize=1)
def _keyword_maps() -> tuple[dict[str, str], frozenset[str]]:
    """Opt-out word -> language, built from the validated file plus the English STOP keywords."""
    lang_of: dict[str, str] = {}
    for code, phrases in _default_phrases().items():
        for word in phrases.opt_out_words:
            lang_of[normalize_keyword(word)] = code
    return lang_of, frozenset(lang_of)


# Public keyword sets. messaging.py and sms.py import these names, so they cover every language.
STOP_WORDS: frozenset[str] = _keyword_maps()[1]


def keyword_language(keyword: str) -> str:
    """The language a normalised opt-out keyword belongs to. Unknown keywords are English."""
    return _keyword_maps()[0].get(keyword, "en")


def classify_keyword(body: str | None) -> str | None:
    """'stop', 'start', 'help' or None, for a raw inbound SMS body."""
    kw = normalize_keyword(body)
    if kw in STOP_WORDS:
        return "stop"
    if kw in START_WORDS and len(kw) > 2:
        return "start"
    if kw in HELP_WORDS:
        return "help"
    return None


def phrases_for(code: str | None) -> SafetyPhrases | None:
    if not code or not str(code).strip():
        return None
    try:
        base = normalise_language(code)
    except UnsupportedLanguageError:
        return None
    return _default_phrases().get(base)


def reply_for(kind: str, business: str, language: str | None) -> str | None:
    """A localised STOP ('opt_out') or HELP reply, or None when the language has none."""
    phrases = phrases_for(language)
    if phrases is None:
        return None
    template = phrases.opt_out_reply if kind == "opt_out" else phrases.help_reply
    return template.replace("{business}", business)


def ai_disclosure_in_language(greeting: str | None, language: str) -> bool:
    """True when the greeting discloses an automated AI in ``language``.

    Accepts the full disclosure sentence or any ``ai_terms`` entry as whole words. A language with
    no phrases cannot be proven compliant, so it returns False.
    """
    phrases = phrases_for(language)
    if phrases is None:
        return False
    text = greeting or ""
    sentence = normalize_keyword(phrases.ai_disclosure)
    if sentence and sentence in normalize_keyword(text):
        return True
    return any(_term_in_text(term, text, phrases.code) for term in phrases.ai_terms)


def wants_human(text: str | None, language: str) -> bool:
    """True when the message contains one of the language's "I want a person" phrases."""
    phrases = phrases_for(language)
    if phrases is None:
        return False
    haystack = normalize_keyword(text)
    return any(normalize_keyword(p) in haystack for p in phrases.human_request if normalize_keyword(p))


def missing_fields(code: str | None) -> list[str]:
    phrases = phrases_for(code)
    if phrases is None:
        return list(ENABLE_REQUIRED)
    out: list[str] = []
    for field_name in ENABLE_REQUIRED:
        value = getattr(phrases, field_name)
        if not value:
            out.append(field_name)
    return out


def is_language_ready(code: str | None) -> bool:
    return not missing_fields(code)


def require_ready(code: str) -> str:
    """Return the base code, or raise :class:`LanguageNotReadyError` naming what is missing."""
    base = normalise_language(code)
    missing = missing_fields(base)
    if missing:
        raise LanguageNotReadyError(base, missing)
    return base


# ------------------------------------------------------------ enablement store


def _read_store(path: Path | None = None) -> dict[str, Any]:
    target = path or ENABLEMENT_STORE_PATH
    if not target.is_file():
        return {}
    try:
        data = json.loads(target.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def enabled_languages(path: Path | None = None) -> frozenset[str]:
    return frozenset(code for code, rec in _read_store(path).items() if isinstance(rec, dict) and rec.get("enabled"))


def enable_language(code: str, path: Path | None = None) -> str:
    """Enable a language, but only when it is ready. A language with missing phrases is refused."""
    base = require_ready(code)
    store = _read_store(path)
    store[base] = {"enabled": True, "enabled_at": datetime.now(timezone.utc).isoformat(timespec="seconds")}
    target = path or ENABLEMENT_STORE_PATH
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(store, ensure_ascii=False, indent=1), encoding="utf-8")
    return base


def disable_language(code: str, path: Path | None = None) -> str:
    base = normalise_language(code)
    store = _read_store(path)
    store.pop(base, None)
    target = path or ENABLEMENT_STORE_PATH
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(store, ensure_ascii=False, indent=1), encoding="utf-8")
    return base
