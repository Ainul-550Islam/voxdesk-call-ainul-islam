"""A3: the cost/privacy policy on the live LLM path, and immediate failover on a quota wall.

Three rules, each of which was previously missing:

* **a paid fallback needs permission** — ``ALLOW_PAID_LLM_FALLBACK=false`` (the
  default) means a fallback may only land on a free tier, so a provider outage
  cannot turn into an unbounded spend;
* **a regulated tenant never runs on a free tier** — dental/medical/legal traffic
  is special-category data and a free tier has no data agreement;
* **a quota wall fails over on the first error** — retrying a provider that has
  already returned 429 costs the caller a turn and cannot succeed.
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from app.agent import llm_factory
from app.agent.errors import ProviderConfigurationError
from app.agent.llm_factory import PRESETS, LLMChoice, plan_voice_choice
from pipecat.processors.frame_processor import FrameProcessor

from app.agent.providers.failover import (
    CircuitState,
    FailoverServiceWrapper,
    is_quota_exhausted,
)

ALL_KEY_ATTRS = ("openai_api_key", "anthropic_api_key", "google_api_key", "groq_api_key")


def _keys(monkeypatch, **present):
    from app.core.config import settings

    for attr in ALL_KEY_ATTRS:
        monkeypatch.setattr(settings, attr, "test-key" if present.get(attr) else "")
    return settings


# --------------------------------------------------------------------------- #
# the fallback chain is filtered, not merely ordered
# --------------------------------------------------------------------------- #

def test_a_paid_fallback_needs_the_flag(monkeypatch):
    _keys(monkeypatch, openai_api_key=True)
    monkeypatch.setattr(llm_factory.settings, "allow_paid_llm_fallback", False)
    assert llm_factory.permitted_fallback_order() == ["groq"]


def test_the_flag_reopens_the_paid_chain(monkeypatch):
    _keys(monkeypatch, openai_api_key=True)
    monkeypatch.setattr(llm_factory.settings, "allow_paid_llm_fallback", True)
    assert llm_factory.permitted_fallback_order() == ["openai", "anthropic", "google", "groq"]


def test_a_regulated_tenant_never_sees_a_free_tier_candidate(monkeypatch):
    monkeypatch.setattr(llm_factory.settings, "allow_paid_llm_fallback", True)
    assert "groq" not in llm_factory.permitted_fallback_order(industry="dental")
    assert llm_factory.permitted_fallback_order(industry="dental") == [
        "openai",
        "anthropic",
        "google",
    ]


def test_an_unregulated_tenant_keeps_the_free_tier(monkeypatch):
    monkeypatch.setattr(llm_factory.settings, "allow_paid_llm_fallback", True)
    assert "groq" in llm_factory.permitted_fallback_order(industry="restaurant")


def test_with_the_flag_off_a_paid_provider_cannot_be_a_fallback(monkeypatch):
    """The concrete consequence: only a paid key configured means no fallback at all."""
    _keys(monkeypatch, openai_api_key=True)          # paid only, no groq key
    monkeypatch.setattr(llm_factory.settings, "allow_paid_llm_fallback", False)
    with pytest.raises(ProviderConfigurationError):
        llm_factory.select_for_use(SimpleNamespace(provider="groq", model="openai/gpt-oss-20b"))


# --------------------------------------------------------------------------- #
# the privacy rule has the last word on the voice choice
# --------------------------------------------------------------------------- #

def test_a_dental_tenant_is_moved_off_the_free_tier(monkeypatch):
    _keys(monkeypatch, openai_api_key=True)
    planned = plan_voice_choice(PRESETS["free"], industry="dental")
    assert planned.provider == "openai"
    assert planned.model == PRESETS[llm_factory.FALLBACK_PRESETS["openai"]].model


def test_a_dental_tenant_with_no_paid_key_is_refused_rather_than_silently_downgraded(monkeypatch):
    _keys(monkeypatch)                                # nothing configured
    with pytest.raises(ProviderConfigurationError) as excinfo:
        plan_voice_choice(PRESETS["free"], industry="medical")
    assert excinfo.value.provider == "groq"


def test_an_unregulated_tenant_keeps_its_free_tier_choice(monkeypatch):
    _keys(monkeypatch, groq_api_key=True)
    planned = plan_voice_choice(PRESETS["free"], industry="restaurant")
    assert planned.provider == "groq"


def test_an_explicit_paid_choice_is_never_rewritten(monkeypatch):
    """This policy only removes free tiers from regulated tenants; it must not
    rewrite a tenant's paid choice, which would be a silent vendor switch."""
    _keys(monkeypatch, openai_api_key=True, groq_api_key=True)
    choice = LLMChoice("openai", "gpt-4o-mini", 250, "custom")
    assert plan_voice_choice(choice, industry="dental") is choice


# --------------------------------------------------------------------------- #
# a quota wall fails over immediately
# --------------------------------------------------------------------------- #

@pytest.mark.parametrize(
    "reason",
    ["429 Too Many Requests", "insufficient_quota", "RESOURCE_EXHAUSTED", "rate limit exceeded"],
)
def test_a_quota_reason_is_recognised(reason: str):
    assert is_quota_exhausted(reason) is True


@pytest.mark.parametrize("reason", ["", "timeout", "HTTP 503", "connection reset"])
def test_a_transient_reason_is_not_a_quota_wall(reason: str):
    assert is_quota_exhausted(reason) is False


class _Proc(FrameProcessor):
    """A real `FrameProcessor`, because the wrapper refuses anything else.

    `FrameProcessor.name` is a read-only property, so the label lives beside it.
    """

    def __init__(self, label: str) -> None:
        super().__init__()
        self.label = label


def _wrapper() -> FailoverServiceWrapper:
    return FailoverServiceWrapper(
        stage="llm",
        primary=("openai", _Proc("openai")),
        fallbacks=[("groq", lambda: _Proc("groq"))],
    )


def test_a_quota_wall_switches_on_the_first_failure():
    wrapper = _wrapper()
    assert wrapper.active_provider == "openai"
    assert wrapper.record_failure("429 Too Many Requests") is True
    assert wrapper.active_provider == "groq"
    assert wrapper.slots[0].state == CircuitState.OPEN


def test_an_ordinary_blip_still_needs_the_threshold():
    wrapper = _wrapper()
    assert wrapper.record_failure("timeout") is False
    assert wrapper.active_provider == "openai"
    assert wrapper.record_failure("timeout") is True
    assert wrapper.active_provider == "groq"


def test_immediate_can_be_requested_without_a_quota_marker():
    wrapper = _wrapper()
    assert wrapper.record_failure("provider said no", immediate=True) is True
    assert wrapper.active_provider == "groq"


# --------------------------------------------------------------------------- #
# the governed failover wiring
# --------------------------------------------------------------------------- #

def test_governed_llm_failover_refuses_a_policy_forbidden_candidate(monkeypatch):
    """A regulated tenant's chain must not even build the free-tier candidate."""
    import app.main  # noqa: F401 - import order: app.ai.runtime pulls the app graph

    from app.ai.runtime import Prepared, governed_llm_failover

    _keys(monkeypatch, groq_api_key=True)
    monkeypatch.setattr(llm_factory.settings, "allow_paid_llm_fallback", True)
    prepared = Prepared(
        choice=LLMChoice("openai", "gpt-4o-mini", 250, "custom"),
        system_prompt=None,
        blocked_output=(),
        timeout_ms=1000,
        prompt_version=1,
        approval_state="approved",
        trace_id="t",
        environment_kind="production",
    )
    runtime_cfg = SimpleNamespace(
        llm_fallback_providers=["groq"], temperature=0.6, max_tokens=120
    )
    primary = _Proc("openai")
    wrapped = governed_llm_failover(
        primary, prepared, runtime_cfg, tenant=SimpleNamespace(industry="dental")
    )
    assert wrapped is primary, "a dental tenant must not get a Groq fallback slot"

    wrapped_free = governed_llm_failover(
        primary, prepared, runtime_cfg, tenant=SimpleNamespace(industry="restaurant")
    )
    assert isinstance(wrapped_free, FailoverServiceWrapper)
