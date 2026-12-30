"""Boosted and medical keywords must use the parameter the chosen model supports.

Deepgram documents `keywords` as "not supported with Nova-3 models; use keyterm
instead", and a Nova-3 request carrying `keywords` is rejected with
ConfigureFailure. The reverse is also true: `keyterm` is a Nova-3 feature.
Sending the wrong one is not a degraded transcript, it is a call that never
starts, so the routing is pinned here at the SDK boundary.

The Deepgram SDK is replaced with a recorder rather than mocked at the HTTP
layer: this test is about which keyword parameter the adapter builds, not about
the wire protocol, and it must run without a key or a network.
"""
from __future__ import annotations

import pytest

from app.agent.providers import stt_providers


class _OptionsRecorder:
    """Stands in for Deepgram's LiveOptions, keeping the kwargs for assertion."""

    def __init__(self, **kwargs):
        self.kwargs = kwargs


class _ServiceRecorder:
    def __init__(self, api_key=None, sample_rate=None, live_options=None, **kwargs):
        self.api_key = api_key
        self.sample_rate = sample_rate
        self.live_options = live_options


@pytest.fixture()
def deepgram_recorder(monkeypatch):
    monkeypatch.setattr(
        stt_providers,
        "require_deepgram",
        lambda: (_ServiceRecorder, _OptionsRecorder),
    )

    class _Settings:
        deepgram_api_key = "dg-test-key"

    return _Settings()


def _build(settings, **kwargs):
    return stt_providers.build_stt_provider(
        "deepgram", configured_settings=settings, **kwargs
    )


def test_nova3_sends_keyterm_and_never_keywords(deepgram_recorder):
    service = _build(
        deepgram_recorder,
        language="en-US",
        boosted_keywords=[("Invisalign", 3.5), ("Dr. Patel", 2.0)],
    )
    kwargs = service.live_options.kwargs
    assert kwargs["model"].startswith("nova-3")
    assert "keywords" not in kwargs, "nova-3 rejects the keywords parameter"
    assert kwargs["keyterm"] == ["Invisalign", "Dr. Patel"], (
        "keyterm takes plain terms: a :boost suffix is silently treated as literal text"
    )


def test_nova3_merges_medical_terms_into_keyterm(deepgram_recorder):
    service = _build(
        deepgram_recorder,
        language="en-US",
        boosted_keywords=[("Invisalign", 2.0)],
        medical=True,
    )
    keyterms = service.live_options.kwargs["keyterm"]
    assert "Invisalign" in keyterms
    assert len(keyterms) == len(set(keyterms)), "keyterms must not repeat"


def test_nova2_keeps_the_weighted_keywords_parameter(deepgram_recorder):
    service = _build(
        deepgram_recorder,
        language="en-US",
        model="nova-2",
        boosted_keywords=[("Invisalign", 3.5)],
    )
    kwargs = service.live_options.kwargs
    assert kwargs["model"] == "nova-2"
    assert kwargs["keywords"] == ["Invisalign:3.5"]
    assert "keyterm" not in kwargs


def test_no_keywords_sends_neither_parameter(deepgram_recorder):
    service = _build(deepgram_recorder, language="en-US")
    kwargs = service.live_options.kwargs
    assert "keyterm" not in kwargs
    assert "keywords" not in kwargs


def test_bengali_stt_request_is_well_formed(deepgram_recorder):
    """The locale the old table got wrong: model, language and filler flag together."""
    service = _build(deepgram_recorder, language="bn-BD")
    kwargs = service.live_options.kwargs
    assert kwargs["model"] == "nova-3"
    assert kwargs["language"] == "bn"
    assert kwargs["filler_words"] is False, "filler words are English-only on the Nova family"
