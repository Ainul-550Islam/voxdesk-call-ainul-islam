"""Validated, per-language safety copy for VoxDesk (P32).

The YAML file is the only source of localized disclosure, compliance command,
human-request, complaint, and reply text.  A regional locale can declare
``base: <language>`` explicitly; there is deliberately no fallback to English
when a language or one of its required fields is missing.  Messaging always
also recognizes the carrier's English STOP/START commands, because those are
compliance commands rather than optional marketing copy.
"""
from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import Any, Mapping

import yaml


DEFAULT_LANGUAGE = "en-US"
REQUIRED_FIELDS = (
    "ai_disclosure",
    "opt_out_words",
    "human_request",
    "complaint",
)
REPLY_FIELDS = ("opt_out_confirmation", "opt_out_failed", "opt_in_confirmation", "help_reply")


class SafetyPhraseError(ValueError):
    """The safety phrase catalog is malformed or incomplete."""


class LanguageNotReadyError(SafetyPhraseError):
    """A language cannot be enabled because required safety copy is absent."""

    def __init__(self, code: str, missing: tuple[str, ...] | list[str]) -> None:
        self.code = code
        self.missing = tuple(missing)
        suffix = ", ".join(self.missing) if self.missing else "required phrases"
        super().__init__(f"Language {code!r} cannot be enabled; missing {suffix}")


@dataclass(frozen=True)
class SafetyPhrases:
    """One fully resolved language's safety contract."""

    code: str
    label: str
    ai_disclosure: str
    disclosure_patterns: tuple[str, ...]
    opt_out_words: tuple[str, ...]
    opt_in_words: tuple[str, ...]
    help_words: tuple[str, ...]
    human_request: tuple[str, ...]
    complaint: tuple[str, ...]
    opt_out_confirmation: str
    opt_out_failed: str
    opt_in_confirmation: str
    help_reply: str
    sample_sentence: str
    source_code: str

    def as_dict(self) -> dict[str, Any]:
        return {
            "code": self.code,
            "source_code": self.source_code,
            "label": self.label,
            "ai_disclosure": self.ai_disclosure,
            "disclosure_patterns": list(self.disclosure_patterns),
            "opt_out_words": list(self.opt_out_words),
            "opt_in_words": list(self.opt_in_words),
            "help_words": list(self.help_words),
            "human_request": list(self.human_request),
            "complaint": list(self.complaint),
            "opt_out_confirmation": self.opt_out_confirmation,
            "opt_out_failed": self.opt_out_failed,
            "opt_in_confirmation": self.opt_in_confirmation,
            "help_reply": self.help_reply,
            "sample_sentence": self.sample_sentence,
        }


def normalize_keyword(value: Any) -> str:
    """Normalize a command without discarding non-Latin scripts.

    The old ``[^a-z]`` expression erased Bengali, Arabic, Hindi and other
    localized keywords.  Unicode alphanumeric characters are retained and
    punctuation/spacing is ignored, so ``STOP!!!`` and ``स्टॉप`` are comparable
    without making ordinary sentences into commands.
    """
    text = unicodedata.normalize("NFKC", str(value or "")).casefold()
    return "".join(char for char in text if char.isalnum())


def normalize_text(value: Any) -> str:
    """Normalize prose for disclosure matching while retaining word boundaries."""
    text = unicodedata.normalize("NFKC", str(value or "")).casefold()
    text = "".join(char if char.isalnum() else " " for char in text)
    return re.sub(r"\s+", " ", text).strip()


def _code_key(value: Any) -> str:
    return str(value or "").strip().replace("_", "-").casefold()


def _string_tuple(value: Any, field: str, code: str) -> tuple[str, ...]:
    if isinstance(value, str):
        value = [value]
    if not isinstance(value, (list, tuple)):
        raise SafetyPhraseError(f"{code}: {field} must be a string or list")
    result = tuple(str(item).strip() for item in value if str(item).strip())
    if not result:
        raise SafetyPhraseError(f"{code}: {field} must not be empty")
    return result


def _resolve_raw(
    code: str,
    raw: Mapping[str, Any],
    languages: Mapping[str, Mapping[str, Any]],
    stack: tuple[str, ...] = (),
) -> dict[str, Any]:
    key = _code_key(code)
    if key in stack:
        raise SafetyPhraseError(f"circular safety phrase inheritance: {stack + (key,)}")
    value = raw.get(key)
    if not isinstance(value, Mapping):
        raise SafetyPhraseError(f"unknown safety phrase language {code!r}")
    base = value.get("base")
    merged: dict[str, Any] = {}
    if base:
        parent_key = _code_key(base)
        parent = _resolve_raw(parent_key, languages, languages, stack + (key,))
        merged.update(parent)
        merged["_source_code"] = parent.get("_source_code", parent_key)
    merged.update(dict(value))
    merged.pop("base", None)
    return merged


def _phrases_from_document(document: Mapping[str, Any]) -> dict[str, SafetyPhrases]:
    raw_languages = document.get("languages")
    if not isinstance(raw_languages, Mapping) or not raw_languages:
        raise SafetyPhraseError("phrases.yaml must contain a non-empty languages mapping")
    languages: dict[str, Mapping[str, Any]] = {
        _code_key(code): value
        for code, value in raw_languages.items()
        if isinstance(value, Mapping)
    }
    if not languages:
        raise SafetyPhraseError("phrases.yaml contains no valid language entries")

    resolved: dict[str, SafetyPhrases] = {}
    for code in languages:
        raw = _resolve_raw(code, languages, languages)
        missing = [field for field in REQUIRED_FIELDS if not raw.get(field)]
        # Replies and a sample are operational requirements too: a language
        # without a localized confirmation must not be enabled.
        missing.extend(field for field in REPLY_FIELDS if not raw.get(field))
        if not raw.get("sample_sentence"):
            missing.append("sample_sentence")
        if missing:
            raise SafetyPhraseError(f"{code}: missing safety fields: {', '.join(missing)}")
        patterns = raw.get("disclosure_patterns") or [raw["ai_disclosure"]]
        resolved[code] = SafetyPhrases(
            code=code,
            source_code=str(raw.get("_source_code") or code),
            label=str(raw.get("label") or code),
            ai_disclosure=str(raw["ai_disclosure"]).strip(),
            disclosure_patterns=_string_tuple(patterns, "disclosure_patterns", code),
            opt_out_words=_string_tuple(raw["opt_out_words"], "opt_out_words", code),
            opt_in_words=_string_tuple(raw.get("opt_in_words") or ["start"], "opt_in_words", code),
            help_words=_string_tuple(raw.get("help_words") or ["help"], "help_words", code),
            human_request=_string_tuple(raw["human_request"], "human_request", code),
            complaint=_string_tuple(raw["complaint"], "complaint", code),
            opt_out_confirmation=str(raw["opt_out_confirmation"]).strip(),
            opt_out_failed=str(raw["opt_out_failed"]).strip(),
            opt_in_confirmation=str(raw["opt_in_confirmation"]).strip(),
            help_reply=str(raw["help_reply"]).strip(),
            sample_sentence=str(raw["sample_sentence"]).strip(),
        )
    return resolved


@lru_cache(maxsize=1)
def _default_document() -> dict[str, SafetyPhrases]:
    path = Path(__file__).with_name("phrases.yaml")
    with path.open("r", encoding="utf-8") as handle:
        document = yaml.safe_load(handle)
    if not isinstance(document, Mapping):
        raise SafetyPhraseError("phrases.yaml must contain a mapping")
    return _phrases_from_document(document)


def load_safety_phrases(path: str | Path | None = None) -> dict[str, SafetyPhrases]:
    """Load and validate phrases, optionally from an explicit test/deployment file."""
    if path is None:
        return dict(_default_document())
    with Path(path).open("r", encoding="utf-8") as handle:
        document = yaml.safe_load(handle)
    if not isinstance(document, Mapping):
        raise SafetyPhraseError("phrases file must contain a mapping")
    return _phrases_from_document(document)


def clear_safety_phrase_cache() -> None:
    """Clear the process-local catalog cache (useful after a deployment reload)."""
    _default_document.cache_clear()


def _lookup(code: str, catalog: Mapping[str, SafetyPhrases] | None = None) -> SafetyPhrases:
    phrases = dict(catalog) if catalog is not None else _default_document()
    requested = _code_key(code)
    if requested in phrases:
        return phrases[requested]
    # Regional inheritance is resolved while loading the YAML: a region gets
    # the inherited record only when it declares ``base: <language>``.  Do not
    # infer that relationship here, or an invented region such as ``es-XX``
    # would silently inherit Spanish safety copy.
    raise LanguageNotReadyError(str(code or ""), ["language"])


def get_safety_phrases(code: str, catalog: Mapping[str, SafetyPhrases] | None = None) -> SafetyPhrases:
    """Return the exact language or its explicitly available base-language copy."""
    return _lookup(code, catalog)


# A descriptive alias used by callers that prefer a verb.
get_language_phrases = get_safety_phrases


def is_language_ready(code: str, catalog: Mapping[str, SafetyPhrases] | None = None) -> bool:
    try:
        _lookup(code, catalog)
    except (SafetyPhraseError, TypeError, ValueError):
        return False
    return True


def missing_safety_phrases(code: str, catalog: Mapping[str, SafetyPhrases] | None = None) -> list[str]:
    try:
        _lookup(code, catalog)
    except LanguageNotReadyError as exc:
        return list(exc.missing)
    except (SafetyPhraseError, TypeError, ValueError):
        return ["language"]
    return []


def require_language_ready(code: str, catalog: Mapping[str, SafetyPhrases] | None = None) -> SafetyPhrases:
    try:
        return _lookup(code, catalog)
    except LanguageNotReadyError:
        raise
    except (SafetyPhraseError, TypeError, ValueError) as exc:
        raise LanguageNotReadyError(str(code or ""), ["language"]) from exc


require_safety_phrases = require_language_ready


def opt_out_words(code: str) -> tuple[str, ...]:
    return require_language_ready(code).opt_out_words


def opt_in_words(code: str) -> tuple[str, ...]:
    return require_language_ready(code).opt_in_words


def help_words(code: str) -> tuple[str, ...]:
    return require_language_ready(code).help_words


def human_request_phrases(code: str) -> tuple[str, ...]:
    return require_language_ready(code).human_request


def complaint_phrases(code: str) -> tuple[str, ...]:
    return require_language_ready(code).complaint


def sample_sentence(code: str) -> str:
    return require_language_ready(code).sample_sentence


def disclosure_patterns(code: str) -> tuple[str, ...]:
    return require_language_ready(code).disclosure_patterns


def localized_reply(code: str, kind: str, business: str = "", *, fallback: bool = False) -> str:
    """Render a localized compliance reply.

    ``fallback`` is reserved for carrier compliance when an old tenant has an
    unready language.  New language enablement never uses this escape hatch.
    """
    try:
        phrases = require_language_ready(code or DEFAULT_LANGUAGE)
    except LanguageNotReadyError:
        if not fallback:
            raise
        phrases = require_language_ready(DEFAULT_LANGUAGE)
    template = {
        "opt_out": phrases.opt_out_confirmation,
        "opt_out_failed": phrases.opt_out_failed,
        "opt_in": phrases.opt_in_confirmation,
        "help": phrases.help_reply,
    }.get(kind)
    if template is None:
        raise ValueError(f"unknown localized reply kind {kind!r}")
    return template.format(business=business)


def keyword_action(body: str, language: str = DEFAULT_LANGUAGE) -> str | None:
    """Return opt_out/opt_in/help for a complete inbound command.

    English carrier commands are always included.  Localized words are added
    only when that language has a complete safety record; an unknown language
    therefore cannot make STOP stop working.
    """
    normalized = normalize_keyword(body)
    if not normalized:
        return None
    english = require_language_ready(DEFAULT_LANGUAGE)
    groups: dict[str, tuple[str, ...]] = {
        "opt_out": english.opt_out_words,
        "opt_in": english.opt_in_words,
        "help": english.help_words,
    }
    try:
        localized = require_language_ready(language or DEFAULT_LANGUAGE)
    except LanguageNotReadyError:
        localized = None
    if localized is not None:
        groups = {
            "opt_out": (*groups["opt_out"], *localized.opt_out_words),
            "opt_in": (*groups["opt_in"], *localized.opt_in_words),
            "help": (*groups["help"], *localized.help_words),
        }
    for action in ("opt_out", "opt_in", "help"):
        if any(normalized == normalize_keyword(word) for word in groups[action]):
            return action
    return None


def contains_human_request(text: str, language: str = DEFAULT_LANGUAGE) -> bool:
    phrases = require_language_ready(language)
    normalized = normalize_text(text)
    return any(normalize_text(phrase) in normalized for phrase in phrases.human_request)


def contains_complaint(text: str, language: str = DEFAULT_LANGUAGE) -> bool:
    phrases = require_language_ready(language)
    normalized = normalize_text(text)
    return any(normalize_text(phrase) in normalized for phrase in phrases.complaint)


__all__ = [
    "DEFAULT_LANGUAGE",
    "REQUIRED_FIELDS",
    "LanguageNotReadyError",
    "SafetyPhraseError",
    "SafetyPhrases",
    "clear_safety_phrase_cache",
    "contains_complaint",
    "contains_human_request",
    "disclosure_patterns",
    "get_language_phrases",
    "get_safety_phrases",
    "help_words",
    "is_language_ready",
    "keyword_action",
    "load_safety_phrases",
    "localized_reply",
    "missing_safety_phrases",
    "normalize_keyword",
    "normalize_text",
    "opt_in_words",
    "opt_out_words",
    "require_language_ready",
    "require_safety_phrases",
    "sample_sentence",
]
