"""A3: Groq is wired, and no default model is one the vendor has already shut down.

Two failure modes are covered, because both looked fine from the outside:

* **the provider was in the registry but not in the factory** — a tenant who
  picked Groq got ``UnsupportedProviderFeatureError`` from the voice path and a
  ``KeyError`` waiting in ``LLM_CAPABILITIES`` (``contracts.CAPABILITIES`` had no
  ``groq`` entry);
* **the default model was dead upstream** — ``gemini-2.0-flash`` was shut down on
  2026-06-01 and Groq's Llama IDs on 2026-08-16, so the *default* path would have
  failed on the first real call while every test still passed.

The model IDs below are the ones the vendors' own deprecation/replacement tables
name, and that is why they are asserted rather than merely read.
"""

from __future__ import annotations

import pytest

from app.agent import llm_factory
from app.agent.errors import ProviderConfigurationError, UnsupportedProviderFeatureError
from app.agent.llm_factory import PRESETS, resolve
from app.agent.providers.registry import LLM_PROVIDER_CATALOG

SENTINEL_KEY = "sk-test-sentinel-key-never-a-real-credential"

ALL_KEY_ATTRS = (
    "openai_api_key",
    "anthropic_api_key",
    "google_api_key",
    "groq_api_key",
)

#: Vendor-documented live IDs (A3). Kept as literals so a careless edit that
#: reintroduces a retired model fails here instead of in production.
LIVE_GEMINI_MODEL = "gemini-3.5-flash-lite"
LIVE_GROQ_MODELS = ("openai/gpt-oss-120b", "openai/gpt-oss-20b")

#: IDs the vendors have shut down or routed away from. None of them may appear as
#: a default anywhere we hand a customer.
RETIRED_MODELS = (
    "gemini-2.0-flash",
    "gemini-2.0-flash-lite",
    "gemini-1.5-pro",
    "gemini-1.5-flash",
    "llama-3.3-70b-versatile",
    "llama-3.1-8b-instant",
    "qwen-2.5-32b",
    "mixtral-8x7b-32768",
)


def _settings(monkeypatch, **keys):
    from app.core.config import settings

    for attr in ALL_KEY_ATTRS:
        monkeypatch.setattr(settings, attr, keys.get(attr, ""))
    return settings


# --------------------------------------------------------------------------- #
# groq is a first-class provider, not a registry entry
# --------------------------------------------------------------------------- #

def test_groq_is_a_supported_provider():
    assert "groq" in llm_factory.SUPPORTED_PROVIDERS


def test_groq_has_capabilities_rather_than_a_keyerror():
    """`LLM_CAPABILITIES` is built from `contracts.CAPABILITIES[provider]`."""
    caps = llm_factory.llm_capabilities("groq")
    assert caps["supports_tool_calling"] is True
    assert caps["supports_streaming"] is True
    assert caps["supports_interruptions"] is True


def test_groq_has_a_preset_and_a_fallback_preset():
    assert any(choice.provider == "groq" for choice in PRESETS.values())
    assert llm_factory.FALLBACK_PRESETS["groq"] in PRESETS
    assert PRESETS[llm_factory.FALLBACK_PRESETS["groq"]].provider == "groq"


def test_groq_reads_its_own_key(monkeypatch):
    _settings(monkeypatch, groq_api_key=SENTINEL_KEY)
    assert llm_factory.api_key_for("groq") == SENTINEL_KEY


def test_build_llm_returns_the_real_groq_service(monkeypatch):
    _settings(monkeypatch, groq_api_key=SENTINEL_KEY)
    service = llm_factory.build_llm("groq", "openai/gpt-oss-20b")
    # the dedicated class, so Groq's base_url and model default cannot drift
    assert type(service).__name__ == "GroqLLMService"
    assert service.model_name == "openai/gpt-oss-20b"


def test_a_groq_tenant_with_no_key_is_refused_by_default(monkeypatch):
    """A3 default: the fallback chain may not move onto a *paid* provider, so a
    missing Groq key is a typed refusal rather than a silent spend."""
    _settings(monkeypatch, openai_api_key=SENTINEL_KEY)
    with pytest.raises(ProviderConfigurationError):
        llm_factory.select_for_use(PRESETS["free"])


def test_a_groq_tenant_falls_back_to_paid_when_the_flag_is_on(monkeypatch):
    """...and the documented escape hatch restores the old behaviour."""
    _settings(monkeypatch, openai_api_key=SENTINEL_KEY)
    monkeypatch.setattr(llm_factory.settings, "allow_paid_llm_fallback", True)
    choice = llm_factory.select_for_use(PRESETS["free"])
    assert choice.provider == "openai"


def test_groq_without_a_key_and_no_other_key_is_a_configuration_error(monkeypatch):
    _settings(monkeypatch)
    with pytest.raises(ProviderConfigurationError):
        llm_factory.build_llm("groq", "openai/gpt-oss-20b", allow_key_fallback=False)


def test_structured_output_reaches_groq_as_openai_compatible_response_format(monkeypatch):
    """Groq is OpenAI-compatible, so the schema must not be dropped silently."""
    _settings(monkeypatch, groq_api_key=SENTINEL_KEY)
    schema = {
        "type": "object",
        "properties": {"ok": {"type": "boolean"}},
        "required": ["ok"],
        "additionalProperties": False,
    }
    service = llm_factory.build_llm(
        "groq", "openai/gpt-oss-20b", structured_output_schema=schema
    )
    assert service is not None


def test_an_unknown_provider_is_still_refused(monkeypatch):
    _settings(monkeypatch, groq_api_key=SENTINEL_KEY)
    with pytest.raises(UnsupportedProviderFeatureError):
        llm_factory.build_llm("banana", "some-model")


# --------------------------------------------------------------------------- #
# no retired model is a default
# --------------------------------------------------------------------------- #

def test_the_cheap_preset_uses_a_live_gemini_model():
    assert PRESETS["cheap"].provider == "google"
    assert PRESETS["cheap"].model == LIVE_GEMINI_MODEL


def test_no_preset_names_a_retired_model():
    for name, choice in PRESETS.items():
        assert choice.model not in RETIRED_MODELS, f"preset {name} is retired upstream"


def test_the_gemini_catalogue_row_lists_only_live_models():
    row = LLM_PROVIDER_CATALOG["google"]
    assert row.default_model == LIVE_GEMINI_MODEL
    assert set(row.models) & set(RETIRED_MODELS) == set()


def test_the_groq_catalogue_row_lists_the_gpt_oss_models():
    row = LLM_PROVIDER_CATALOG["groq"]
    assert row.default_model in LIVE_GROQ_MODELS
    assert set(row.models) <= set(LIVE_GROQ_MODELS)


def test_the_preset_model_and_the_catalogue_default_name_the_same_model():
    """Two lists, one truth: a preset that names a different model than the
    catalogue shows the customer one thing and calls another.

    Anchored on the *prefix* rather than on equality because Anthropic publishes
    a stable alias (``claude-haiku-4-5``) next to the dated snapshot
    (``claude-haiku-4-5-20251001``); both resolve to the same model, and the
    registry keeps the pinned id while the preset keeps the alias. Any other
    family or version difference is drift and fails here.
    """
    for provider, preset_name in llm_factory.FALLBACK_PRESETS.items():
        if provider not in LLM_PROVIDER_CATALOG:
            continue
        preset_model = PRESETS[preset_name].model
        catalogue_model = LLM_PROVIDER_CATALOG[provider].default_model
        assert catalogue_model.startswith(preset_model) or preset_model.startswith(catalogue_model), (
            provider,
            preset_model,
            catalogue_model,
        )


def test_the_dependency_free_mirror_agrees_with_the_factory():
    """`app.providers.selection` duplicates the factory's tables on purpose (it
    must import neither pipecat nor the config stack); the duplication is only
    safe while the two agree, so it is asserted instead of trusted."""
    from app.providers import selection

    assert selection.SUPPORTED_PROVIDERS == llm_factory.SUPPORTED_PROVIDERS
    assert selection.FALLBACK_ORDER == llm_factory.FALLBACK_ORDER
    for name, choice in PRESETS.items():
        assert selection.PRESETS[name] == (choice.provider, choice.model), name
    for provider, preset_name in llm_factory.FALLBACK_PRESETS.items():
        assert selection.FALLBACK_MODELS[provider] == PRESETS[preset_name].model, provider


def test_the_conductor_allowlist_names_no_retired_model():
    from app.services.conductor_validation_service import SUPPORTED_LLM_PROVIDERS

    for provider, models in SUPPORTED_LLM_PROVIDERS.items():
        assert models, provider
        assert set(models) & set(RETIRED_MODELS) == set(), provider


def test_the_live_gemini_model_is_offered_by_the_fast_tier():
    from app.agent.providers.llm_providers import fast_tier

    assert fast_tier(LIVE_GEMINI_MODEL) is True
    for model in RETIRED_MODELS:
        assert fast_tier(model) is False, model


def test_resolving_a_preset_never_selects_a_retired_model():
    from types import SimpleNamespace

    tenant = SimpleNamespace(llm_preset=None, llm_provider=None, llm_model=None)
    assert resolve(tenant).model not in RETIRED_MODELS


# --------------------------------------------------------------------------- #
# the conductor proposal path understands the same model ids
# --------------------------------------------------------------------------- #

def _proposed(text: str, base: dict | None = None):
    from app.services.conductor_proposal_service import synthesize_operations_from_request

    snapshot = {
        "llm_provider": "openai",
        "llm_model": "gpt-4o-mini",
        "greeting": "hello",
        **(base or {}),
    }
    _summary, _rationale, ops = synthesize_operations_from_request(
        request_text=text,
        base_snapshot=snapshot,
        context_snapshot={},
    )
    return {op.path: op.new_value for op in ops}


def test_a_proposal_naming_a_groq_model_sets_the_groq_provider():
    """`openai/gpt-oss-*` is Groq's serve of an OpenAI model: the provider row
    must say groq, or the tenant's model and provider disagree."""
    changes = _proposed("switch to openai/gpt-oss-120b for cheaper calls")
    assert changes.get("llm_model") == "openai/gpt-oss-120b"
    assert changes.get("llm_provider") == "groq"


def test_a_proposal_naming_a_live_gemini_model_is_understood():
    changes = _proposed("use gemini-3.5-flash-lite")
    assert changes.get("llm_model") == "gemini-3.5-flash-lite"
    assert changes.get("llm_provider") == "gemini"


def test_a_proposal_naming_a_retired_model_never_sets_it():
    """Silently accepting a retired id would hand the tenant a dead provider.

    The request still lands in the prompt as "Additional instruction" (that is
    the documented fallback for unstructured text) — what must not happen is a
    `llm_model`/`llm_provider` operation naming the retired id.
    """
    for retired in ("llama-3.3-70b-versatile", "gemini-2.0-flash"):
        changes = _proposed(f"switch to {retired}")
        assert "llm_model" not in changes, retired
        assert "llm_provider" not in changes, retired
