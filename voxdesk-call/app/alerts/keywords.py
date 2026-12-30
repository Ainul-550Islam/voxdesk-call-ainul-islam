# File: app/alerts/keywords.py — F17: the pure half of a keyword rule
"""Match a caller's words against a rule's keyword list. No database, no clock.

This module exists separately from :mod:`app.alerts.evaluator` for one structural
reason: the *live* half of F17 lives in :mod:`app.telephony.live_scoring`, whose
docstring promises it "touches no database, clock or network". Importing the
evaluator there would drag SQLAlchemy and the ORM models into a module that is
deliberately a pure function of its inputs. So the matching primitive lives here,
where both halves can import it without breaking that promise.

Four decisions inside the matcher:

**Word boundaries, not substrings.** ``"cancel"`` must not fire on
``"cancellation"``... unless the operator asked for that, which is why the rule
carries a ``match`` mode (``word`` by default, ``substring`` on request). A
substring default turns ``"refund"`` into a monitor for ``"refunded"``,
``"refunding"`` and every other inflection the operator did not choose.

**Bengali has no ASCII word boundary.** ``\\b`` in Python is based on ``\\w``,
which does include Bengali letters, so ``\\b`` actually works for a Bengali word
followed by a space. It does *not* work when the keyword is followed by a Bengali
punctuation mark such as ``।`` (danda), because that is not ``\\w``. The matcher
therefore treats any non-alphanumeric character (Unicode-aware) as a boundary.

**Case folding is Unicode-aware**, so ``"বাতিল"`` and a differently-cased Latin
word both behave, and ``case_sensitive=True`` is available for operators who
genuinely mean it (a product code, a competitor's exact spelling).

**Nothing about the caller's sentence is kept.** The function returns *which
configured keywords hit*, never the text around them. That return value is what
travels into an alert event and a chat channel, and a keyword alert that quotes
the caller is a PII leak wearing a monitoring label.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any, Iterable, Mapping, Sequence

#: The metric name a keyword rule uses. Kept here so the evaluator, the route
#: validator and the tests cannot drift apart.
KEYWORD_METRIC = "keyword"

#: A rule with more than this many keywords is a search engine, not an alert.
MAX_KEYWORDS = 20
#: Longest single keyword. Long enough for a phrase, short enough that the row
#: stays readable in the API response.
MAX_KEYWORD_LENGTH = 64
#: Longest text the matcher will look at. A turn is a sentence or two; a pasted
#: document should not turn every evaluation into a scan of 100 kB.
MAX_TEXT_LENGTH = 4000

MATCH_ANY = "any"
MATCH_ALL = "all"
MATCH_MODES = (MATCH_ANY, MATCH_ALL)

MODE_WORD = "word"
MODE_SUBSTRING = "substring"
BOUNDARY_MODES = (MODE_WORD, MODE_SUBSTRING)

KEYWORD_RULE_INVALID = "ALERT_KEYWORD_RULE_INVALID"

_NON_ALNUM = re.compile(r"[^\w]", re.UNICODE)


class KeywordRuleError(ValueError):
    """A rule whose keyword configuration cannot be used as written."""

    def __init__(self, message: str, *, code: str = KEYWORD_RULE_INVALID) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


@dataclass(frozen=True, slots=True)
class KeywordSpec:
    """A validated keyword list. Construct with :func:`parse_keyword_params`."""

    keywords: tuple[str, ...]
    match: str = MATCH_ANY
    boundary: str = MODE_WORD
    case_sensitive: bool = False

    def __post_init__(self) -> None:
        if not self.keywords:
            raise KeywordRuleError("a keyword rule needs at least one keyword")
        if self.match not in MATCH_MODES:
            raise KeywordRuleError(f"match must be one of {list(MATCH_MODES)}")
        if self.boundary not in BOUNDARY_MODES:
            raise KeywordRuleError(f"boundary must be one of {list(BOUNDARY_MODES)}")

    @property
    def folded(self) -> tuple[str, ...]:
        return self.keywords if self.case_sensitive else tuple(
            word.lower() for word in self.keywords
        )

    def as_dict(self) -> dict[str, Any]:
        return {
            "keywords": list(self.keywords),
            "match": self.match,
            "boundary": self.boundary,
            "case_sensitive": self.case_sensitive,
        }


def parse_keyword_params(params: Mapping[str, Any] | None) -> KeywordSpec:
    """Validate ``alert_rules.params`` for a keyword rule.

    Raises :class:`KeywordRuleError` with a message an operator can act on. Every
    refusal here is a rule that would otherwise silently never fire, which is the
    worst failure mode for a monitor.
    """
    data = dict(params or {})
    raw = data.get("keywords")
    if raw is None:
        raise KeywordRuleError("a keyword rule needs params.keywords")
    if isinstance(raw, str):
        # A comma-separated string is what a form field sends. Accepting it here
        # is cheaper than making every client remember the array shape.
        candidates: Sequence[Any] = [part for part in raw.split(",")]
    elif isinstance(raw, Iterable):
        candidates = list(raw)
    else:
        raise KeywordRuleError("params.keywords must be a list of strings")

    keywords: list[str] = []
    seen: set[str] = set()
    for entry in candidates:
        if not isinstance(entry, str):
            raise KeywordRuleError("every keyword must be a string")
        word = entry.strip()
        if not word:
            continue
        if len(word) > MAX_KEYWORD_LENGTH:
            raise KeywordRuleError(
                f"keyword {word[:20]!r}… is longer than {MAX_KEYWORD_LENGTH} characters"
            )
        lowered = word.lower()
        if lowered in seen:
            continue
        seen.add(lowered)
        keywords.append(word)
    if not keywords:
        raise KeywordRuleError("a keyword rule needs at least one non-empty keyword")
    if len(keywords) > MAX_KEYWORDS:
        raise KeywordRuleError(f"at most {MAX_KEYWORDS} keywords per rule")

    match = str(data.get("match") or MATCH_ANY).strip().lower()
    boundary = str(data.get("boundary") or MODE_WORD).strip().lower()
    case_sensitive = bool(data.get("case_sensitive", False))
    if match not in MATCH_MODES:
        raise KeywordRuleError(f"params.match must be one of {list(MATCH_MODES)}")
    if boundary not in BOUNDARY_MODES:
        raise KeywordRuleError(f"params.boundary must be one of {list(BOUNDARY_MODES)}")
    return KeywordSpec(
        keywords=tuple(keywords),
        match=match,
        boundary=boundary,
        case_sensitive=case_sensitive,
    )


def _is_word_char(char: str) -> bool:
    return bool(char) and (char.isalnum() or char == "_")


def _has_word_boundary(text: str, start: int, end: int) -> bool:
    """True when ``text[start:end]`` is not embedded in a longer word.

    Unicode-aware on purpose: ``\\b``-based ``re`` would refuse to see a Bengali
    keyword followed by ``।`` as a whole word.
    """
    before_ok = start == 0 or not _is_word_char(text[start - 1])
    after_ok = end >= len(text) or not _is_word_char(text[end])
    return before_ok and after_ok


def _occurrences(haystack: str, needle: str, *, boundary: str) -> int:
    if not needle:
        return 0
    if boundary == MODE_SUBSTRING:
        return haystack.count(needle)
    count = 0
    start = haystack.find(needle)
    while start != -1:
        end = start + len(needle)
        if _has_word_boundary(haystack, start, end):
            count += 1
        start = haystack.find(needle, start + 1)
    return count


def match_keywords(text: str | None, spec: KeywordSpec) -> tuple[str, ...]:
    """Which configured keywords appear in ``text``.

    Returns each keyword at most once, in the order the rule declared them, so two
    callers hitting the same two words produce byte-identical alert payloads.
    """
    body = (text or "")[:MAX_TEXT_LENGTH]
    if not body:
        return ()
    haystack = body if spec.case_sensitive else body.lower()
    hits: list[str] = []
    for original, folded in zip(spec.keywords, spec.folded, strict=True):
        if _occurrences(haystack, folded, boundary=spec.boundary):
            hits.append(original)
    if spec.match == MATCH_ALL and len(hits) != len(spec.keywords):
        return ()
    return tuple(hits)


def matches(text: str | None, spec: KeywordSpec) -> bool:
    return bool(match_keywords(text, spec))


def count_matching_turns(texts: Iterable[str | None], spec: KeywordSpec) -> int:
    """How many of ``texts`` contain a hit. Used by the windowed sampler."""
    return sum(1 for text in texts if matches(text, spec))


def describe_spec(spec: KeywordSpec) -> str:
    """One line for `alert_rules` descriptions and alert bodies."""
    joined = ", ".join(spec.keywords[:6])
    if len(spec.keywords) > 6:
        joined += f", +{len(spec.keywords) - 6} more"
    mode = "all of" if spec.match == MATCH_ALL else "any of"
    how = "" if spec.boundary == MODE_WORD else " (substring)"
    return f"keyword {mode} [{joined}]{how}"
