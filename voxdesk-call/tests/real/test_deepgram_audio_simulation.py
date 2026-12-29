"""Feature 49 with a real key: Deepgram speaks, noise is mixed, Deepgram listens.

The repository already proves the *measurement* without a provider
(``tests/services/test_audio_simulation.py``, 33 tests, deterministic scripted
voices). What that cannot prove is that the two Deepgram calls the service makes
are the right two calls: ``linear16`` in a WAV container on ``/v1/speak`` (the
default is MP3, which cannot be mixed as PCM) and raw WAV on ``/v1/listen`` with
a transcript at the documented path.

So this file is the honest half: it runs only with ``DEEPGRAM_API_KEY`` and
``VOXDESK_REAL_INTEGRATION=1``, records the measurement it made, and skips with a
written ``SKIPPED_NO_CREDENTIALS`` ledger entry otherwise. No key, no claim —
which is why the feature matrix says ``LIVE_FAKE`` until someone runs it.

Run it with:

    VOXDESK_REAL_INTEGRATION=1 DEEPGRAM_API_KEY=… \\
      PYTHONPATH=. python -m pytest tests/real/test_deepgram_audio_simulation.py -q
"""
from __future__ import annotations

import pytest

pytestmark = [pytest.mark.asyncio, pytest.mark.real_provider]

REFERENCE = "Your appointment is confirmed for ten thirty tomorrow."


@pytest.mark.timeout(180)
async def test_deepgram_round_trip_survives_office_noise(
    request: pytest.FixtureRequest, evidence_writer
) -> None:
    """Speak → mix at 20 dB SNR → transcribe → WER under 20%."""
    from tests.real.conftest import require_provider_env

    env = require_provider_env("deepgram", request=request, evidence_writer=evidence_writer)
    key = env["DEEPGRAM_API_KEY"]

    from app.services.audio_simulation_service import (
        DeepgramSynthesizer,
        DeepgramTranscriber,
        mix_at_snr,
        synthesize_noise,
        word_error_rate,
    )

    synthesizer = DeepgramSynthesizer(api_key=key)
    transcriber = DeepgramTranscriber(api_key=key)

    try:
        speech = await synthesizer.synthesize(
            REFERENCE, voice="", language="en", sample_rate=16000
        )
        assert speech[:4] == b"RIFF", "the service must ask for a WAV container"
        assert len(speech) > 8000, f"a 3-second reply should be more than {len(speech)} bytes"

        noise = synthesize_noise("office", seconds=max(len(speech) / 32000.0, 2.0), sample_rate=16000)
        mixed = mix_at_snr(speech, noise, 20.0, sample_rate=16000)

        transcript = await transcriber.transcribe(mixed, sample_rate=16000, language="en")
        assert transcript.strip(), "a real transcript came back empty"

        report = word_error_rate(REFERENCE, transcript)
        assert report.wer <= 0.20, f"WER {report.wer:.3f} on {transcript!r}"

        evidence_writer.record(
            provider="deepgram",
            status="PASS",
            test_node=request.node.nodeid,
            model="aura-2-thalia-en+nova-3",
            details={
                "stage": "tts_asr_round_trip",
                "snr_db": 20.0,
                "wer": round(report.wer, 4),
                "reference_words": report.reference_words,
                "transcript": transcript,
                "speech_bytes": len(speech),
            },
        )
    except Exception as exc:
        evidence_writer.record(
            provider="deepgram",
            status="FAIL",
            test_node=request.node.nodeid,
            reason=str(exc),
        )
        raise
