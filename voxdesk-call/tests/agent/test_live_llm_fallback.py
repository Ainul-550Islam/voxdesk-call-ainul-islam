# File: tests/agent/test_live_llm_fallback.py — A3: what happens when the live LLM says no
"""The plan named this file; A3's coverage lived in ``test_llm_cost_policy.py``.

Two different things are tested here, because "fallback" means two different
things in this codebase and only one of them is about money:

* **The circuit breaker** (:class:`~app.agent.providers.failover.FailoverServiceWrapper`).
  A live call is mid-sentence when a provider starts refusing. The wrapper has to
  move the call to the next provider *during the call*, without treating one
  dropped packet as a dead provider — a voice that changes mid-sentence is a
  defect the caller can hear.
* **Who is allowed to be in that chain** (``llm_factory``). Groq's free tier is
  the cheapest and lowest-latency option and is also a provider that may retain
  the audio of a medical call, so a regulated tenant must never be moved onto it
  — not even as a fallback, which is exactly when nobody is watching.

Everything here runs against fakes and a fake clock. Nothing contacts a provider;
the "live" in the filename means the *call* is live, not the network.
"""

from __future__ import annotations

import pytest
from pipecat.frames.frames import ErrorFrame, TextFrame
from pipecat.processors.frame_processor import FrameDirection, FrameProcessor

from app.agent import llm_factory
from app.agent.llm_factory import (
    FALLBACK_ORDER,
    FALLBACK_PRESETS,
    PRESETS,
    SUPPORTED_PROVIDERS,
    is_regulated_industry,
    permitted_fallback_order,
    plan_voice_choice,
    provider_is_free_tier,
)
from app.agent.providers.failover import (
    CircuitState,
    FailoverServiceWrapper,
    ProviderSlot,
    is_quota_exhausted,
)
from app.agent.providers.model_catalog import CATALOG


class FakeService(FrameProcessor):
    """A provider service that does nothing, like every service in a fake test."""

    def __init__(self, provider: str) -> None:
        super().__init__()
        self.provider = provider


class FakeClock:
    def __init__(self, start: float = 1000.0) -> None:
        self.now = start

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds


def build(*, fallbacks: int = 2, **kwargs) -> tuple[FailoverServiceWrapper, FakeClock]:
    clock = FakeClock()
    wrapper = FailoverServiceWrapper(
        stage="LLM",
        primary=FakeService("openai"),
        fallbacks=[FakeService(f"fallback{i}") for i in range(1, fallbacks + 1)],
        clock=clock,
        **kwargs,
    )
    return wrapper, clock


# --------------------------------------------------------------- the reason ---


@pytest.mark.parametrize(
    "reason",
    [
        "429 Too Many Requests",
        "openai says: insufficient_quota",
        "Rate limit reached for gpt-4o-mini",
        "RATE_LIMIT",
        "resource_exhausted",
        "billing_hard_limit_reached",
        "quota",
    ],
)
def test_a_quota_wall_is_recognised_however_the_provider_words_it(reason: str) -> None:
    assert is_quota_exhausted(reason) is True


@pytest.mark.parametrize(
    "reason",
    ["", None, "connection reset", "500 internal server error", "timeout", "model overloaded"],
)
def test_an_ordinary_blip_is_not_a_quota_wall(reason: str | None) -> None:
    assert is_quota_exhausted(reason) is False


# ---------------------------------------------------------- circuit breaker ---


def test_one_failure_does_not_change_the_voice_mid_sentence() -> None:
    wrapper, _ = build(failure_threshold=2)

    assert wrapper.record_failure("connection reset") is False
    assert wrapper.active_provider == "openai"
    assert wrapper.failover_events == []


def test_the_threshold_moves_the_call_to_the_next_provider() -> None:
    wrapper, _ = build(failure_threshold=2)

    wrapper.record_failure("connection reset")
    assert wrapper.record_failure("connection reset") is True

    assert wrapper.active_provider == "fallback1"
    assert wrapper.failover_events == [
        {"stage": "llm", "from_provider": "openai", "to_provider": "fallback1", "reason": "connection reset"}
    ]


def test_a_quota_wall_moves_the_call_on_the_first_failure() -> None:
    wrapper, _ = build(failure_threshold=5)

    assert wrapper.record_failure("429 Too Many Requests") is True
    assert wrapper.active_provider == "fallback1"


def test_an_explicit_immediate_flag_does_not_need_a_quota_reason() -> None:
    wrapper, _ = build(failure_threshold=5)

    assert wrapper.record_failure("weird", immediate=True) is True
    assert wrapper.active_provider == "fallback1"


def test_failures_older_than_the_window_do_not_count() -> None:
    wrapper, clock = build(failure_threshold=2, window_seconds=30.0)

    wrapper.record_failure("connection reset")
    clock.advance(31.0)  # the first failure is now outside the window
    assert wrapper.record_failure("connection reset") is False
    assert wrapper.active_provider == "openai"


def test_the_stage_is_normalised_so_metrics_do_not_split_on_case() -> None:
    wrapper, _ = build()
    wrapper.record_failure("boom", immediate=True)
    assert wrapper.failover_events[0]["stage"] == "llm"


def test_a_cooled_down_provider_becomes_half_open_then_reopens_on_the_next_failure() -> None:
    wrapper, clock = build(failure_threshold=1, cooldown_seconds=60.0)
    wrapper.record_failure("boom")  # opens openai, switches to fallback1

    clock.advance(61.0)
    wrapper._refresh_circuits()  # what `active_slot` does before every read
    assert wrapper.slots[0].state is CircuitState.HALF_OPEN
    # A half-open provider is on trial: the next failure must re-open it at once.
    wrapper._active_index = 0
    assert wrapper.record_failure("boom") is True
    assert wrapper.slots[0].state is CircuitState.OPEN
    assert wrapper.active_provider != "openai"


def test_switching_walks_forward_and_wraps_around_a_closed_first_slot() -> None:
    wrapper, clock = build(fallbacks=2, failure_threshold=1, cooldown_seconds=60.0)
    wrapper.record_failure("boom")  # -> fallback1
    wrapper.record_failure("boom")  # -> fallback2
    assert wrapper.active_provider == "fallback2"

    clock.advance(61.0)  # openai is half-open, i.e. not open, so it can be chosen
    wrapper.record_failure("boom")
    assert wrapper.active_provider == "openai"


def test_when_every_provider_is_open_the_wrapper_says_so_instead_of_looping() -> None:
    wrapper, _ = build(fallbacks=1, failure_threshold=1, cooldown_seconds=600.0)
    wrapper.record_failure("boom")  # openai open -> fallback1
    assert wrapper.record_failure("boom") is False  # nothing left to switch to
    assert wrapper.active_provider == "fallback1"
    assert len(wrapper.failover_events) == 1


def test_a_single_provider_wrapper_can_never_switch() -> None:
    clock = FakeClock()
    wrapper = FailoverServiceWrapper(stage="llm", primary=FakeService("only"), clock=clock)

    assert wrapper.record_failure("429", immediate=True) is False
    assert wrapper.active_provider == "only"
    assert wrapper.slots[0].state is CircuitState.OPEN


def test_a_factory_slot_is_built_lazily_and_only_once() -> None:
    built: list[str] = []

    def factory() -> FakeService:
        built.append("built")
        return FakeService("made")

    clock = FakeClock()
    wrapper = FailoverServiceWrapper(
        stage="llm", primary=FakeService("openai"), fallbacks=[("made", factory)], clock=clock
    )
    assert built == []  # constructing the wrapper must not build providers

    wrapper.record_failure("429", immediate=True)
    assert built == ["built"]
    assert wrapper.active_provider == "made"


def test_a_slot_with_neither_a_processor_nor_a_factory_is_a_programming_error() -> None:
    slot = ProviderSlot(name="empty")
    with pytest.raises(RuntimeError):
        slot.get_processor()


# ------------------------------------------------ the silent-failure guard ---


@pytest.mark.asyncio
async def test_an_error_frame_from_a_provider_is_raised_not_swallowed() -> None:
    """The wrapper intercepts the provider's own push, so an ErrorFrame cannot vanish."""
    service = FakeService("openai")
    FailoverServiceWrapper(stage="llm", primary=service)

    with pytest.raises(RuntimeError, match="Provider emitted ErrorFrame"):
        await service.push_frame(ErrorFrame(error="quota exhausted"))


@pytest.mark.asyncio
async def test_ordinary_frames_still_flow_through_the_interception() -> None:
    received: list[object] = []
    service = FakeService("openai")
    wrapper = FailoverServiceWrapper(stage="llm", primary=service)

    async def capture(frame, direction=FrameDirection.DOWNSTREAM):
        received.append(frame)

    # The wrapper's own push is what the intercepted push calls into.
    wrapper.push_frame = capture  # type: ignore[method-assign]
    await service.push_frame(TextFrame(text="hello"))

    assert len(received) == 1
    assert isinstance(received[0], TextFrame)


# ------------------------------------------------- who may be in the chain ---


def test_every_fallback_provider_has_a_preset_that_names_its_model() -> None:
    for provider in FALLBACK_ORDER:
        assert provider in FALLBACK_PRESETS, f"{provider} can be fallen back to with no model chosen"
        assert FALLBACK_PRESETS[provider] in PRESETS


def test_groq_is_the_free_tier_and_the_others_are_not() -> None:
    assert provider_is_free_tier("groq") is True
    assert provider_is_free_tier("GROQ") is True
    assert provider_is_free_tier("openai") is False
    assert provider_is_free_tier("") is False


@pytest.mark.parametrize("industry", ["medical", "clinic", "legal", "insurance", "bank", " Pharmacy "])
def test_a_regulated_industry_is_recognised(industry: str) -> None:
    assert is_regulated_industry(industry) is True


@pytest.mark.parametrize("industry", [None, "", "retail", "logistics", "restaurant"])
def test_an_unregulated_industry_is_not(industry: str | None) -> None:
    assert is_regulated_industry(industry) is False


def test_a_regulated_tenant_never_falls_back_onto_a_free_tier(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(llm_factory.settings, "allow_paid_llm_fallback", True, raising=False)

    order = permitted_fallback_order(industry="medical")

    assert "groq" not in order
    assert order == [p for p in FALLBACK_ORDER if p != "groq"]


def test_without_permission_a_paid_fallback_is_not_allowed_but_the_free_one_is(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(llm_factory.settings, "allow_paid_llm_fallback", False, raising=False)

    assert permitted_fallback_order(industry="retail") == ["groq"]
    assert permitted_fallback_order() == ["groq"]


def test_a_regulated_voice_choice_on_a_free_tier_is_moved_to_a_paid_provider(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(llm_factory, "_has_key", lambda provider: provider == "openai")

    planned = plan_voice_choice(PRESETS["free"], industry="medical")

    assert planned.provider == "openai"
    assert planned.provider != "groq"


def test_a_regulated_voice_choice_with_no_paid_key_is_refused_loudly(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(llm_factory, "_has_key", lambda provider: False)

    with pytest.raises(llm_factory.ProviderConfigurationError):
        plan_voice_choice(PRESETS["free"], industry="medical")


def test_an_unregulated_tenant_keeps_the_choice_it_made(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(llm_factory, "_has_key", lambda provider: True)

    assert plan_voice_choice(PRESETS["free"], industry="retail") is PRESETS["free"]


#: Presets whose model id is **not** in ``model_catalog.py``. This is a real drift
#: found while writing this file: the catalog still lists `claude-3-5-haiku-latest`,
#: `gemini-1.5-flash` and no Groq row at all, while the presets name the models A3
#: moved to. It is pinned rather than fixed here — the catalog is data about
#: providers, nothing on the call path reads it (`git grep "models_for("` in `app/`
#: finds only the module itself), and rewriting a provider catalog to match a
#: preset table would be guessing at which one is current.
KNOWN_CATALOG_DRIFT = {
    ("anthropic", "claude-haiku-4-5"),
    ("anthropic", "claude-sonnet-4-5"),
    ("google", "gemini-3.5-flash-lite"),
    ("groq", "openai/gpt-oss-20b"),
}


def test_preset_models_are_in_the_catalog_except_a_known_documented_drift() -> None:
    live = {(spec.provider, spec.model_id) for spec in CATALOG if not spec.is_deprecated()}
    assert live, "the catalog has no live models at all — that is a different failure"

    outside = {
        (choice.provider, choice.model)
        for choice in PRESETS.values()
        if (choice.provider, choice.model) not in live
    }
    # A *new* drift fails this test; an entry that gets catalogued disappears from
    # the set and also fails it, so the set has to be edited deliberately.
    assert outside == KNOWN_CATALOG_DRIFT


def test_every_preset_provider_is_one_the_factory_can_build() -> None:
    for name, choice in PRESETS.items():
        assert choice.provider in SUPPORTED_PROVIDERS, f"preset {name!r} names an unbuildable provider"
