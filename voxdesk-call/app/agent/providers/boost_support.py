"""Which speech-to-text providers receive a keyword boost list (P13).

Kept in its own tiny module so the vocabulary service can import it without
pulling in the Pipecat provider adapters.

The set is taken from app/agent/providers/stt_providers.py, where each listed
provider's adapter is built with the boosted keyword list. A provider not listed
here gets no boost, and the skip is logged rather than hidden.
"""

from __future__ import annotations

KEYWORD_BOOST_PROVIDERS: frozenset[str] = frozenset(
    {"deepgram", "assemblyai", "openai_whisper", "azure", "google", "soniox"}
)

#: Providers whose adapter actually sends the terms on the wire (Deepgram keyterm,
#: Soniox context.terms, OpenAI prompt). The others
#: (assemblyai, azure, google, whisper_local) receive the list on
#: a stored attribute but do not transmit it, so their skip is logged.
WIRE_BOOST_PROVIDERS: frozenset[str] = frozenset({"deepgram", "soniox", "openai_whisper"})
