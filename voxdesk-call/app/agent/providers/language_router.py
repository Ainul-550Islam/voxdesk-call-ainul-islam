"""F1 — one place that answers "which engine speaks this locale, at what cost, and then what?".

Before this module the answer was spread over three call sites: the locale catalogue
(`app/core/languages.json`) knew *which* engines document a language, the provider
registry knew *which* providers are implemented, and nothing knew which of the
survivors is the cheap one or what to try when it fails.

Routing rules, in the order they are applied
--------------------------------------------
1. **Coverage decides eligibility, never price.** An engine is a candidate only if
   the locale catalogue says it documents that language. Bengali has no
   ElevenLabs Flash v2.5 voice, so Flash is not a candidate for Bengali however
   cheap it is.
2. **The catalogue's primary stays primary.** It was chosen in
   `app/core/languages.json` on documented grounds (a native voice, not a
   neighbouring locale's), and re-deciding that from a price table would silently
   move Bengali off its native voice. Price therefore orders the *fallbacks* and
   annotates the primary; it does not overrule coverage.
3. **An unverified price never becomes zero.** `PROVIDER_PRICES` only carries
   numbers this repository can point at (`docs/CAPACITY_MODEL.md` list prices).
   Everything else is ``None``, sorts last among fallbacks, and is named in
   ``Routing.unpriced``. This mirrors ``app/ai/costs.py``: a missing price stays
   unknown.
4. **Unimplemented providers are never candidates.** A provider with no real
   adapter (see ``ProviderSpec.implemented``) cannot voice or transcribe anything,
   so it is filtered before the ranking rather than after.

What this module deliberately does *not* do
-------------------------------------------
* It does not read ``settings``. ``resolve_language_config`` is ``lru_cache``d and
  must stay a pure function of the locale, so "is this provider configured?" is an
  optional injected predicate (``available=``) instead of a global lookup.
* It does not invent cross-provider STT fallbacks. Only Deepgram publishes a
  language coverage matrix in this repository (``stt_models`` in
  `app/core/languages.json`), so STT fallbacks are drawn from the models that
  matrix documents. Guessing that Soniox or Azure "probably" handle a language is
  exactly the kind of claim this repository's truth rules forbid.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field
from typing import Any

from app.agent.providers.registry import STT_PROVIDER_CATALOG, TTS_PROVIDER_CATALOG
from app.core.i18n import (
    STT_MODEL_COVERAGE,
    TtsTarget,
    get_profile,
    stt_options,
    tts_options,
)

#: Per-call-minute list prices, USD. The only numbers this repository can point
#: at: `docs/CAPACITY_MODEL.md` ("Cost component" table). A provider absent from
#: this map has **no verified price here** — it is not free, it is unknown, and
#: treating "unknown" as "cheap" is how a cost model quietly becomes fiction.
PROVIDER_PRICES: dict[str, dict[str, float]] = {
    "stt": {
        # "Deepgram nova-2 streaming STT | streaming pay-as-you-go | $0.00430"
        "deepgram": 0.00430,
    },
    "tts": {
        # "TTS option A — ElevenLabs eleven_turbo_v2_5 | ~400 chars/min | $0.02400"
        "elevenlabs": 0.02400,
        # "TTS option B — Cartesia sonic-english | streaming PCM16 | $0.01100"
        # Cartesia is listed here because the price is documented, even though the
        # provider has no adapter in this build and is therefore not a candidate.
        "cartesia": 0.01100,
    },
}

#: Where those prices come from, so a reader never has to take them on trust.
PRICE_SOURCE = "docs/CAPACITY_MODEL.md — 'Cost component' table (list prices)"

KINDS = ("stt", "tts")


@dataclass(frozen=True)
class RoutedTarget:
    """One concrete candidate: engine, model/voice, locale, and its price if known."""

    provider: str
    model: str
    language: str
    voice: str | None = None
    usd_per_minute: float | None = None

    @property
    def priced(self) -> bool:
        return self.usd_per_minute is not None

    def as_dict(self) -> dict[str, Any]:
        return {
            "provider": self.provider,
            "model": self.model,
            "language": self.language,
            "voice": self.voice,
            "usd_per_minute": self.usd_per_minute,
        }

    @classmethod
    def from_target(cls, target: TtsTarget, prices: Mapping[str, float]) -> RoutedTarget:
        return cls(
            provider=target.provider,
            model=target.model,
            language=target.language,
            voice=target.voice,
            usd_per_minute=prices.get(target.provider),
        )


@dataclass(frozen=True)
class Routing:
    """The whole answer: what to use, what to try next, and why."""

    kind: str
    locale: str
    primary: RoutedTarget
    fallbacks: tuple[RoutedTarget, ...] = ()
    reason: str = ""
    #: Providers kept as fallbacks whose price is not verified in this repository.
    unpriced: tuple[str, ...] = field(default_factory=tuple)

    @property
    def candidates(self) -> tuple[RoutedTarget, ...]:
        return (self.primary, *self.fallbacks)

    @property
    def cheapest_verified(self) -> RoutedTarget | None:
        """The cheapest candidate with a *verified* price, or None if none has one."""
        priced = [c for c in self.candidates if c.priced]
        if not priced:
            return None
        return min(priced, key=lambda c: (c.usd_per_minute or 0.0, c.provider))

    def as_dict(self) -> dict[str, Any]:
        return {
            "kind": self.kind,
            "locale": self.locale,
            "primary": self.primary.as_dict(),
            "fallbacks": [f.as_dict() for f in self.fallbacks],
            "reason": self.reason,
            "unpriced": list(self.unpriced),
            "cheapest_verified": (
                self.cheapest_verified.as_dict() if self.cheapest_verified else None
            ),
            "price_source": PRICE_SOURCE,
        }


def _explicitly_covers(provider: str, model: str, language: str) -> bool:
    """Coverage that names this language, ignoring the ``"*"`` wildcard.

    ``model_covers`` treats ``"*"`` as "handles whatever the provider covers",
    which is the right answer for *pinning an operator's model* but the wrong
    answer for *promising a fallback*: nova-2's ``"*"`` does not mean nova-2 can
    transcribe Bengali, and the A1 correction exists precisely because someone
    believed it could. A fallback therefore needs the language named explicitly.
    """
    coverage = STT_MODEL_COVERAGE.get(provider, {}).get(model)
    if not coverage or "*" in coverage:
        return False
    # Vendor tables mix case (`en-US`, `bn-IN`): compare lowered, or an exact
    # locale match would silently fail and take the fallback away with it.
    lowered = {str(code).lower() for code in coverage}
    base = str(language or "").split("-")[0].lower()
    return base in lowered or str(language).lower() in lowered


def _implemented(catalog: Mapping[str, Any], provider: str) -> bool:
    spec = catalog.get(provider)
    return bool(spec is not None and getattr(spec, "implemented", False))


def _order_fallbacks(
    targets: Iterable[RoutedTarget],
) -> tuple[tuple[RoutedTarget, ...], tuple[str, ...]]:
    """Cheapest verified price first; unverified prices keep catalogue order after.

    Sorting unknown prices *last* rather than as zero is the whole point: a
    provider whose price nobody verified must never win a "cheapest" comparison.
    """
    targets = list(targets)
    priced = sorted(
        (t for t in targets if t.priced), key=lambda t: (t.usd_per_minute or 0.0, t.provider)
    )
    unpriced = [t for t in targets if not t.priced]
    return tuple(priced + unpriced), tuple(t.provider for t in unpriced)


class LanguageRouter:
    """Locale-aware routing for the two audio stages. Stateless and cheap to call."""

    @staticmethod
    def choose(
        locale: str | None,
        kind: str,
        *,
        available: Callable[[str], bool] | None = None,
    ) -> Routing:
        """The engine for `locale`/`kind`, its ordered fallbacks, and the reason.

        ``available`` is an optional predicate (usually "this provider has a key").
        It filters *fallbacks* only: the primary comes from the locale catalogue,
        and silencing it because a key is missing here would make routing depend on
        process environment — precisely what breaks an ``lru_cache``d caller.
        """
        wanted = str(kind or "").strip().lower()
        if wanted not in KINDS:
            raise ValueError(f"unknown routing kind {kind!r}; expected one of {list(KINDS)}")

        profile = get_profile(locale)
        prices = PROVIDER_PRICES[wanted]

        if wanted == "stt":
            return LanguageRouter._choose_stt(profile.code, prices, available)
        return LanguageRouter._choose_tts(profile.code, prices, available)

    # ---------------------------------------------------------------- stt ---

    @staticmethod
    def _choose_stt(
        locale: str,
        prices: Mapping[str, float],
        available: Callable[[str], bool] | None,
    ) -> Routing:
        settings = stt_options(locale)
        primary = RoutedTarget(
            provider=str(settings["provider"]),
            model=str(settings["model"]),
            language=str(settings["language"]),
            usd_per_minute=prices.get(str(settings["provider"])),
        )
        if not _implemented(STT_PROVIDER_CATALOG, primary.provider):
            raise ValueError(
                f"the locale catalogue routes {locale} to {primary.provider!r}, which has "
                "no STT adapter in this build"
            )

        # Fallbacks, in two documented tiers:
        #   1. other models of the same provider whose coverage names this language
        #      (nova-3 -> nova-2 only where nova-2 really documents it);
        #   2. other *providers* the generated catalogue lists for this locale, each
        #      with the code that provider documents (Azure says bn-IN, not bn-BD).
        # Nothing here is inferred: tier 2 exists because L1 transcribed the vendor
        # tables, and a locale without an entry simply has no tier-2 candidate.
        others: list[RoutedTarget] = []
        for provider, models in STT_MODEL_COVERAGE.items():
            if provider != primary.provider:
                continue
            for model in models:
                if model == primary.model or not _explicitly_covers(
                    provider, model, primary.language
                ):
                    continue
                others.append(
                    RoutedTarget(
                        provider=provider,
                        model=model,
                        language=primary.language,
                        usd_per_minute=prices.get(provider),
                    )
                )
        cross_provider: list[RoutedTarget] = []
        variant_notes: list[str] = []
        for alternate in get_profile(locale).stt_alternates:
            if alternate.provider == primary.provider:
                continue
            if not _implemented(STT_PROVIDER_CATALOG, alternate.provider):
                continue
            if alternate.model not in STT_MODEL_COVERAGE.get(alternate.provider, {}):
                continue
            if not _explicitly_covers(alternate.provider, alternate.model, alternate.language):
                continue
            cross_provider.append(
                RoutedTarget(
                    provider=alternate.provider,
                    model=alternate.model,
                    language=alternate.language,
                    usd_per_minute=prices.get(alternate.provider),
                )
            )
            if alternate.match != "exact":
                variant_notes.append(
                    f"{alternate.provider} documents {alternate.language} ({alternate.match})"
                )
        if available is not None:
            others = [t for t in others if available(t.provider)]
            cross_provider = [t for t in cross_provider if available(t.provider)]

        same_provider, same_unpriced = _order_fallbacks(others)
        cross_ordered, cross_unpriced = _order_fallbacks(cross_provider)
        fallbacks = same_provider + cross_ordered
        unpriced = tuple(dict.fromkeys(same_unpriced + cross_unpriced))
        reason = (
            f"{primary.provider}/{primary.model} is the documented model for {locale} "
            f"(language {primary.language})"
            + (f"; {len(fallbacks)} documented fallback(s)" if fallbacks else "")
            + (f"; {'; '.join(variant_notes)}" if variant_notes else "")
            + (
                "; no other engine documents this locale in the generated catalogue"
                if not fallbacks
                else ""
            )
        )
        return Routing(
            kind="stt",
            locale=locale,
            primary=primary,
            fallbacks=fallbacks,
            reason=reason,
            unpriced=unpriced,
        )

    # ---------------------------------------------------------------- tts ---

    @staticmethod
    def _choose_tts(
        locale: str,
        prices: Mapping[str, float],
        available: Callable[[str], bool] | None,
    ) -> Routing:
        settings = tts_options(locale)
        primary = RoutedTarget(
            provider=str(settings["provider"]),
            model=str(settings["model"]),
            language=str(settings["language"]),
            voice=settings.get("voice"),
            usd_per_minute=prices.get(str(settings["provider"])),
        )
        if not _implemented(TTS_PROVIDER_CATALOG, primary.provider):
            raise ValueError(
                f"the locale catalogue routes {locale} to {primary.provider!r}, which has "
                "no TTS adapter in this build"
            )

        others: list[RoutedTarget] = []
        for raw in settings.get("fallbacks") or ():
            target = RoutedTarget(
                provider=str(raw["provider"]),
                model=str(raw["model"]),
                language=str(raw.get("language") or ""),
                voice=raw.get("voice"),
                usd_per_minute=prices.get(str(raw["provider"])),
            )
            if target.provider == primary.provider and target.model == primary.model:
                continue
            if not _implemented(TTS_PROVIDER_CATALOG, target.provider):
                continue
            others.append(target)
        if available is not None:
            others = [t for t in others if available(t.provider)]

        fallbacks, unpriced = _order_fallbacks(others)
        if fallbacks:
            reason = (
                f"{primary.provider}/{primary.model} is the documented native voice for "
                f"{locale}; fallbacks ordered by verified price"
            )
        else:
            reason = (
                f"{primary.provider}/{primary.model} is the only documented voice for "
                f"{locale} in the catalogue — there is no fallback to fail over to"
            )
        return Routing(
            kind="tts",
            locale=locale,
            primary=primary,
            fallbacks=fallbacks,
            reason=reason,
            unpriced=unpriced,
        )


__all__ = [
    "KINDS",
    "PRICE_SOURCE",
    "PROVIDER_PRICES",
    "LanguageRouter",
    "RoutedTarget",
    "Routing",
]
