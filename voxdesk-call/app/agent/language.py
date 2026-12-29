"""Provider-catalog language resolution and per-agent allowlists (P31)."""
from __future__ import annotations

from dataclasses import dataclass
from functools import lru_cache
from typing import Any

from app.core.i18n import (
    DEFAULT_LANGUAGE,
    LANGUAGES,
    deepgram_options,
    elevenlabs_options,
    get_profile,
    llm_language_instruction,
    require_profile,
)

MULTILINGUAL_CODES = frozenset({"multi", "auto", "multilingual"})


@dataclass(frozen=True)
class LanguageRuntimeProfile:
    code: str
    is_multilingual: bool
    stt_language: str
    stt_model: str
    tts_model: str
    llm_instruction: str
    stt_provider: str = "deepgram"
    tts_provider: str = "elevenlabs"
    tts_language: str = ""


@lru_cache(maxsize=256)
def resolve_language_config(
    language: str | None = None, *, require_safety: bool = True
) -> LanguageRuntimeProfile:
    """Resolve concrete STT/TTS providers and their own language codes.

    ``multi`` retains the existing Deepgram/ElevenLabs auto-detection mode.
    Concrete languages are selected only from providers that explicitly
    catalogued them; an unknown code or a missing side of the route raises
    instead of falling back to English.
    """
    from app.services.language_catalog_service import (
        canonical_language_code,
        canonical_locale_code,
        route_for_language,
    )

    raw = (language or DEFAULT_LANGUAGE).strip()
    if raw.lower() in MULTILINGUAL_CODES:
        return LanguageRuntimeProfile(
            code="multi",
            is_multilingual=True,
            stt_language="multi",
            stt_model="nova-3",
            tts_model="eleven_multilingual_v2",
            stt_provider="deepgram",
            tts_provider="elevenlabs",
            tts_language="multi",
            llm_instruction=(
                "\n\nLANGUAGE: Multilingual auto-detection is enabled. Detect the language "
                "spoken by the caller on each turn and reply fluently in that same language. "
                "If the caller switches languages mid-call, switch with them seamlessly."
            ),
        )

    # Validate before doing any provider selection.  This also rejects an
    # invented regional code rather than reducing it to a known base blindly.
    canonical_language_code(raw)
    if require_safety:
        from app.core.safety_phrases import require_language_ready

        # Catalog discovery can explicitly use require_safety=False, but live
        # runtime resolution must never enable a language without disclosure,
        # opt-out, human-request, complaint, and reply copy.
        require_language_ready(raw)
    route = route_for_language(raw, require_configured=False)
    requested = canonical_locale_code(raw)
    # Prefer a configured/selectable candidate when one exists.  With no
    # credentials, retain the catalog route so status and builder errors remain
    # truthful instead of hiding the fact that no live route is available.
    stt_candidates = route.get("available_stt") or route["stt"]
    tts_candidates = route.get("available_tts") or route["tts"]
    stt = _preferred_candidate(stt_candidates, ("deepgram", "elevenlabs", "assemblyai", "google", "azure", "soniox", "openai_whisper"))
    tts = _preferred_candidate(tts_candidates, ("elevenlabs", "cartesia", "google", "azure", "minimax", "deepgram", "openai", "fish_audio"))
    stt_provider = str(stt["provider"])
    tts_provider = str(tts["provider"])
    stt_model = _model_for(stt_provider, "stt", raw)
    tts_model = _model_for(tts_provider, "tts", raw)
    return LanguageRuntimeProfile(
        code=requested,
        is_multilingual=False,
        # Pipecat builders accept a Language enum/locale and apply the
        # provider-specific mapper themselves.  Store that locale, not the
        # vendor wire code (for example ElevenLabs' ``amh`` or Google's
        # ``cmn-Hans-CN``), or a second mapper cannot consume it.
        stt_language=str(stt["locale"]),
        stt_model=stt_model,
        tts_model=tts_model,
        llm_instruction=llm_language_instruction(requested),
        stt_provider=stt_provider,
        tts_provider=tts_provider,
        tts_language=str(tts["locale"]),
    )


def _preferred_candidate(candidates: list[dict[str, Any]], preference: tuple[str, ...]) -> dict[str, Any]:
    by_provider = {str(item["provider"]): item for item in candidates}
    for provider in preference:
        if provider in by_provider:
            return by_provider[provider]
    if not candidates:
        raise ValueError("language route has no providers")
    return candidates[0]


def _model_for(provider: str, category: str, language: str) -> str:
    from app.agent.providers.registry import resolve_provider_spec

    if category == "stt" and provider == "deepgram":
        return str(deepgram_options(language)["model"])
    if category == "tts" and provider == "elevenlabs":
        return str(elevenlabs_options(language)["model"])
    return resolve_provider_spec(category, provider).default_model


def supported_languages_catalog() -> list[dict[str, Any]]:
    """Return the provider catalog plus the explicit auto-detect mode."""
    from app.services.language_catalog_service import language_catalog

    items = language_catalog()["languages"]
    items.append({
        "code": "multi",
        "label": "Multilingual (Auto-Detect)",
        "deepgram_language": "multi",
        "deepgram_model": "nova-3",
        "elevenlabs_model": "eleven_multilingual_v2",
        "multilingual": True,
    })
    return items


SWITCH_LANGUAGE_TOOL_SCHEMA: dict[str, Any] = {
    "type": "function",
    "function": {
        "name": "switch_language",
        "description": (
            "Switch the active conversation language and TTS voice when the caller "
            "speaks or requests another supported language."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "language": {
                    "type": "string",
                    "description": "Target BCP-47 language code (e.g. 'es', 'fr', 'de', 'ar', 'hi').",
                },
            },
            "required": ["language"],
        },
    },
}


def resolve_voice_for_language(
    language: str,
    voice_switch_map: dict[str, str] | None = None,
    default_voice_id: str | None = None,
) -> str | None:
    """Resolve the TTS `voice_id` for `language` from `voice_switch_map`."""
    if not voice_switch_map:
        return default_voice_id
    norm = (language or "").strip().lower()
    base = norm.split("-")[0]
    for candidate in (language, norm, base):
        if candidate and candidate in voice_switch_map:
            return voice_switch_map[candidate]
    return default_voice_id


def execute_switch_language(
    target_language: str,
    *,
    allowed_languages: list[str] | None = None,
    voice_switch_map: dict[str, str] | None = None,
    default_voice_id: str | None = None,
) -> dict[str, Any]:
    """Validate and switch the call language within `allowed_languages`."""
    raw = (target_language or "").strip().lower()
    base = raw.split("-")[0]
    if allowed_languages:
        allowed_norm = {lang.strip().lower().split("-")[0] for lang in allowed_languages}
        if "multi" not in allowed_norm and "auto" not in allowed_norm and base not in allowed_norm:
            raise ValueError(
                f"Language '{target_language}' is not in agent allowed_languages {allowed_languages}"
            )
    try:
        profile = resolve_language_config(target_language)
    except ValueError as exc:
        raise ValueError(f"Language '{target_language}' cannot be routed: {exc}") from exc
    voice_id = resolve_voice_for_language(profile.code, voice_switch_map, default_voice_id)
    return {
        "ok": True,
        "language": profile.code,
        "stt_language": profile.stt_language,
        "stt_model": profile.stt_model,
        "tts_model": profile.tts_model,
        "tts_language": profile.tts_language,
        "stt_provider": profile.stt_provider,
        "tts_provider": profile.tts_provider,
        "voice_id": voice_id,
    }


# ============================================ P12-07: per-agent language allowlist ==========

REPLY_POLICIES = ("follow_caller", "primary_only")


@dataclass(frozen=True)
class LanguagePolicy:
    """Which languages this agent may speak, and what it does outside that set."""

    primary: str = DEFAULT_LANGUAGE
    allowlist: tuple[str, ...] = (DEFAULT_LANGUAGE,)
    reply_policy: str = "follow_caller"
    fallback_phrase: str = "Sorry, I can only help in English."
    detect_multilingual: bool = False

    def validate(self) -> list[str]:
        problems: list[str] = []
        if self.reply_policy not in REPLY_POLICIES:
            problems.append(f"languages.reply_policy must be one of {list(REPLY_POLICIES)}")
        if not self.allowlist:
            problems.append("languages.allowlist must contain at least one language")
        # P31 removed the fixed 13-language ceiling.  Validation is based on
        # the provider catalog, not on a hardcoded regional allowlist.
        unknown = [code for code in self.allowlist if not _is_known_language(code)]
        if unknown:
            problems.append(f"languages.allowlist contains unsupported codes: {unknown}")
        from app.core.safety_phrases import is_language_ready

        unsafe = [
            code for code in self.allowlist
            if code.lower() not in MULTILINGUAL_CODES
            and _is_known_language(code)
            and not is_language_ready(code)
        ]
        if unsafe:
            problems.append(
                f"languages.allowlist contains languages without required safety phrases: {unsafe}"
            )
        if not _is_known_language(self.primary):
            problems.append(f"languages.primary {self.primary!r} is not a supported language")
        elif self.primary.lower() not in MULTILINGUAL_CODES and not is_language_ready(self.primary):
            problems.append(
                f"languages.primary {self.primary!r} is missing required safety phrases"
            )
        if self.primary not in self.allowlist and _is_known_language(self.primary):
            problems.append("languages.primary must also appear in the allowlist")
        if not self.fallback_phrase or len(self.fallback_phrase) > 200:
            problems.append("languages.fallback_phrase must be 1..200 characters")
        if self.detect_multilingual and len(self.allowlist) < 2:
            problems.append("languages.detect_multilingual needs at least two allowed languages")
        return problems

    def allows(self, code: str) -> bool:
        raw = (code or "").strip()
        if not raw:
            return False
        if raw.lower() in MULTILINGUAL_CODES:
            return self.detect_multilingual
        from app.core.safety_phrases import is_language_ready

        if not is_language_ready(raw):
            return False
        try:
            base = canonical_language_code(raw)
        except ValueError:
            return False
        allowed_bases = set()
        for allowed in self.allowlist:
            if not is_language_ready(allowed):
                continue
            try:
                allowed_bases.add(canonical_language_code(allowed))
            except ValueError:
                continue
        return base in allowed_bases

    def as_dict(self) -> dict[str, Any]:
        return {
            "primary": self.primary,
            "allowlist": list(self.allowlist),
            "reply_policy": self.reply_policy,
            "fallback_phrase": self.fallback_phrase,
            "detect_multilingual": self.detect_multilingual,
        }


def canonical_language_code(code: str) -> str:
    from app.services.language_catalog_service import canonical_language_code as canonical

    return canonical(code)


def _is_known_language(code: str | None) -> bool:
    if not code:
        return False
    if str(code).strip().lower() in MULTILINGUAL_CODES:
        return True
    try:
        canonical_language_code(code)
    except ValueError:
        return False
    from app.services.language_catalog_service import language_catalog

    return any(
        row["code"] == canonical_language_code(code) and row["supported"]
        for row in language_catalog()["languages"]
    )


@lru_cache(maxsize=512)
def _resolved_policy_fields(
    codes: tuple[str, ...],
    language: str | None,
    reply_policy: str,
    fallback_phrase: str | None,
) -> tuple[str, tuple[str, ...], str, str, bool, tuple[str, ...]]:
    detect = any(code.lower() in MULTILINGUAL_CODES for code in codes)
    known = [code for code in codes if code.lower() not in MULTILINGUAL_CODES]
    primary = (language or (known[0] if known else DEFAULT_LANGUAGE)).strip()
    if not known:
        known = [primary]
    if primary not in known:
        known = [primary, *known]
    # Normalize known codes to Pipecat's spelling, while retaining regional
    # aliases in the allowlist where they were explicitly supplied.
    normalized: list[str] = []
    for code in known:
        try:
            from app.services.language_catalog_service import canonical_locale_code

            normalized.append(canonical_locale_code(code))
        except ValueError:
            normalized.append(code)
    known = list(dict.fromkeys(normalized))
    if primary not in known:
        primary = known[0]
    if fallback_phrase is None:
        try:
            label = require_profile(primary).name
        except ValueError:
            label = primary
        fallback_phrase = f"Sorry, I can only help in {label}."
    policy = LanguagePolicy(
        primary=primary,
        allowlist=tuple(known),
        reply_policy=reply_policy if reply_policy in REPLY_POLICIES else "follow_caller",
        fallback_phrase=fallback_phrase,
        detect_multilingual=detect,
    )
    return (
        policy.primary,
        policy.allowlist,
        policy.reply_policy,
        policy.fallback_phrase,
        policy.detect_multilingual,
        tuple(policy.validate()),
    )


def build_language_policy(
    *,
    languages: Any = None,
    language: str | None = None,
    reply_policy: str = "follow_caller",
    fallback_phrase: str | None = None,
) -> LanguagePolicy:
    """Build a validated policy from agent config."""
    raw_codes: list[str] = []
    if isinstance(languages, str):
        raw_codes = [part.strip() for part in languages.split(",") if part.strip()]
    elif isinstance(languages, (list, tuple, set)):
        raw_codes = [str(part).strip() for part in languages if str(part).strip()]
        if not raw_codes:
            raise ValueError("languages.allowlist must contain at least one language")
    fields = _resolved_policy_fields(tuple(raw_codes), language, reply_policy, fallback_phrase)
    policy = LanguagePolicy(
        primary=fields[0],
        allowlist=fields[1],
        reply_policy=fields[2],
        fallback_phrase=fields[3],
        detect_multilingual=fields[4],
    )
    if fields[5]:
        raise ValueError("; ".join(fields[5]))
    return policy


@dataclass(frozen=True)
class LanguageDecision:
    allowed: bool
    reply_language: str
    spoken_language: str
    instruction: str = ""
    fallback_phrase: str = ""

    def as_dict(self) -> dict[str, Any]:
        return {
            "allowed": self.allowed,
            "reply_language": self.reply_language,
            "spoken_language": self.spoken_language,
            "instruction": self.instruction,
            "fallback_phrase": self.fallback_phrase,
        }


def decide_language(detected: str | None, policy: LanguagePolicy) -> LanguageDecision:
    """Map a detected language onto the policy without guessing outside it."""
    candidate = (detected or "").strip()
    if not candidate or candidate.lower() in MULTILINGUAL_CODES:
        return LanguageDecision(True, policy.primary, policy.primary)
    if not policy.allows(candidate):
        return LanguageDecision(
            allowed=False,
            reply_language=policy.primary,
            spoken_language=policy.primary,
            instruction=(
                "The caller is speaking a language this agent does not support. Say the fallback "
                "phrase once, in the agent's primary language, and offer to continue there."
            ),
            fallback_phrase=policy.fallback_phrase,
        )
    if policy.reply_policy == "primary_only":
        return LanguageDecision(
            True,
            policy.primary,
            policy.primary,
            f"The caller may speak another allowed language, but always reply in {policy.primary}.",
        )
    try:
        from app.services.language_catalog_service import canonical_locale_code, route_for_language

        resolved = canonical_locale_code(candidate)
        # A regional variant is allowed only when its base route is supported.
        route_for_language(resolved, require_configured=False)
    except ValueError:
        return LanguageDecision(
            False,
            policy.primary,
            policy.primary,
            "The caller language has no complete STT/TTS route; use the fallback phrase.",
            policy.fallback_phrase,
        )
    return LanguageDecision(True, resolved, resolved)


def _canonical_code(code: str) -> str:
    from app.services.language_catalog_service import canonical_locale_code

    return canonical_locale_code(code)


def detection_constraints(policy: LanguagePolicy) -> dict[str, Any]:
    """STT/LLM constraints that keep detection inside the allowlist."""
    return {
        "allowed_languages": list(policy.allowlist),
        "stt_language": "multi" if (policy.detect_multilingual and len(policy.allowlist) > 1) else policy.primary,
        "stt_model": "nova-3" if (policy.detect_multilingual and len(policy.allowlist) > 1) else "nova-2",
        "llm_instruction": (
            "Only speak these languages: "
            + ", ".join(policy.allowlist)
            + ". If the caller uses another language, apologise once in "
            + policy.primary
            + " and offer to continue in it."
        ),
        "fallback_phrase": policy.fallback_phrase,
    }


__all__ = [
    "LanguageDecision",
    "LanguagePolicy",
    "LanguageRuntimeProfile",
    "build_language_policy",
    "decide_language",
    "detection_constraints",
    "execute_switch_language",
    "resolve_language_config",
    "resolve_voice_for_language",
    "supported_languages_catalog",
    "SWITCH_LANGUAGE_TOOL_SCHEMA",
]
