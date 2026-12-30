"""A4: the speech-to-speech Live model is one the vendor still runs.

The cascaded pipeline was migrated off dead models in A3; the **speech-to-speech**
path kept ``gemini-2.0-flash-exp`` in four separate places. Google shut the 2.0
Live models down on 2025-12-09, and its model list now marks ``gemini-live-1`` as
the stable production default for ``BidiGenerateContent``
(https://ai.google.dev/gemini-api/docs/models).

Because the id is repeated in four places — the session default, the carrier
runtime setting, the provider registry row and the model catalogue — the useful
test is not "one of them changed" but "they agree", plus a blacklist so the
retired ids cannot quietly come back.
"""

from __future__ import annotations

import pytest

from app.agent.providers.model_catalog import UnknownModelError, get_model, models_for
from app.agent.providers.registry import S2S_PROVIDER_CATALOG
from app.agent.s2s.gemini_live import GeminiLiveSession
from app.carriers_v2.settings import get_carrier_v2_settings

LIVE_MODEL = "gemini-live-1"

#: Live-API ids Google has shut down or that are only kept as legacy previews.
RETIRED_LIVE_MODELS = (
    "gemini-2.0-flash-exp",
    "gemini-2.0-flash-live-001",
    "gemini-live-2.5-flash-preview",
    "gemini-2.5-flash-native-audio-preview-12-2025",
)


def _session(model: str | None = None) -> GeminiLiveSession:
    if model is None:
        session = GeminiLiveSession(api_key="test-key")
    else:
        session = GeminiLiveSession(api_key="test-key", model=model)
    return session


# --------------------------------------------------------------------------- #
# one id, four places, they must agree
# --------------------------------------------------------------------------- #

def test_the_session_defaults_to_the_stable_live_model():
    assert _session().model == LIVE_MODEL


def test_the_carrier_runtime_default_matches_the_session_default():
    assert get_carrier_v2_settings().gemini_live_model == _session().model


def test_the_registry_row_default_matches_the_session_default():
    assert S2S_PROVIDER_CATALOG["gemini_live"].default_model == _session().model


def test_the_registry_offers_the_free_tier_variant_too():
    """`gemini-live-1` is paid-tier only; `gemini-4-live` is the documented
    free-tier Live model, so an operator without a paid key still has a choice."""
    assert "gemini-4-live" in S2S_PROVIDER_CATALOG["gemini_live"].models


def test_the_model_catalogue_knows_the_same_live_model():
    spec = get_model("google", LIVE_MODEL)
    assert spec.kind == "s2s"
    assert spec.supports_realtime is True
    assert spec.supports_tools is True
    assert LIVE_MODEL in [s.model_id for s in models_for(kind="s2s")]


# --------------------------------------------------------------------------- #
# the retired ids stay retired
# --------------------------------------------------------------------------- #

@pytest.mark.parametrize("retired", RETIRED_LIVE_MODELS)
def test_a_retired_live_model_is_not_a_default_anywhere(retired: str):
    assert _session().model != retired
    assert get_carrier_v2_settings().gemini_live_model != retired
    row = S2S_PROVIDER_CATALOG["gemini_live"]
    assert row.default_model != retired
    assert retired not in row.models


@pytest.mark.parametrize("retired", RETIRED_LIVE_MODELS)
def test_a_retired_live_model_is_not_in_the_catalogue(retired: str):
    with pytest.raises(UnknownModelError):
        get_model("google", retired)


# --------------------------------------------------------------------------- #
# the wire format
# --------------------------------------------------------------------------- #

def test_the_setup_message_carries_the_models_prefix_exactly_once():
    """The catalogue uses bare ids and older config rows carried the prefix;
    both must reach the socket as ``models/<id>``, never ``models/models/<id>``."""
    assert _session()._setup_payload()["setup"]["model"] == f"models/{LIVE_MODEL}"
    prefixed = _session(f"models/{LIVE_MODEL}")._setup_payload()["setup"]["model"]
    assert prefixed == f"models/{LIVE_MODEL}"
    assert "models/models/" not in prefixed


def test_the_default_url_pins_v1beta():
    """BidiGenerateContent lives on v1beta: an SDK/URL default of v1 returns 404."""
    from app.agent.s2s.gemini_live import DEFAULT_URL

    assert DEFAULT_URL.endswith("v1beta.GenerativeService.BidiGenerateContent")
    assert not DEFAULT_URL.endswith("v1.GenerativeService.BidiGenerateContent")
