"""A4/F3: the widget actually sends microphone audio and plays the agent's voice.

Before this the embed asked for microphone permission and then handed the stream
to nothing: `getUserMedia` was called, `encodePipecatAudioFrame` existed, and the
two were never connected. `decodePipecatFrame` already returned `kind: "audio"`
frames, which were then dropped on the floor.

The audio arithmetic is pure, so it is verified by running the real file under
Node rather than by asserting that a string appears in it:

* float → PCM16 is clamped (a loud sample must saturate, not wrap to silence),
* PCM16 → float round-trips,
* the microphone resampler produces 16 kHz from 48 kHz and 44.1 kHz input,
* the playback helper schedules chunks in order on one context.

Node is optional in this environment, so these tests skip (not pass) when it is
absent — a skipped audio test is honest, a green test that never ran is not.
"""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
WIDGET = REPO / "widget" / "embed.js"
NODE = shutil.which("node")

pytestmark = pytest.mark.skipif(NODE is None, reason="node is not installed")


def run_node(script: str) -> dict:
    """Execute a small Node program that requires the real widget file."""
    program = (
        f"const w = require({json.dumps(str(WIDGET))});\n"
        "const api = globalThis.VoxDeskWidget;\n"
        "const out = (() => {\n"
        f"{script}\n"
        "})();\n"
        "process.stdout.write(JSON.stringify(out));\n"
    )
    proc = subprocess.run(
        [NODE, "-e", program], capture_output=True, text=True, timeout=60
    )
    assert proc.returncode == 0, proc.stderr
    return json.loads(proc.stdout)


def test_the_widget_parses_as_javascript() -> None:
    proc = subprocess.run([NODE, "--check", str(WIDGET)], capture_output=True, text=True)
    assert proc.returncode == 0, proc.stderr


def test_float_samples_become_clamped_pcm16() -> None:
    """A sample above 1.0 must saturate at 32767, not wrap to a negative value."""
    result = run_node(
        """
        const bytes = api.float32ToPcm16(new Float32Array([0, 0.5, -0.5, 1.5, -2.0]));
        const view = new DataView(bytes.buffer);
        return {
          length: bytes.length,
          samples: [0, 1, 2, 3, 4].map((i) => view.getInt16(i * 2, true)),
        };
        """
    )
    assert result["length"] == 10                       # two bytes per sample
    assert result["samples"][0] == 0
    assert result["samples"][1] == 16384                # 0.5 * 0x7fff rounded
    assert result["samples"][2] == -16384
    assert result["samples"][3] == 32767                # clamped, not wrapped
    assert result["samples"][4] == -32768


def test_pcm_round_trips_back_to_float() -> None:
    result = run_node(
        """
        const pcm = api.float32ToPcm16(new Float32Array([0.0, 0.25, -0.25, 0.75]));
        const back = api.pcm16ToFloat32(pcm);
        return { values: Array.from(back) };
        """
    )
    values = result["values"]
    assert len(values) == 4
    assert values[0] == pytest.approx(0.0, abs=1e-4)
    assert values[1] == pytest.approx(0.25, abs=1e-3)
    assert values[2] == pytest.approx(-0.25, abs=1e-3)
    assert values[3] == pytest.approx(0.75, abs=1e-3)


@pytest.mark.parametrize("source_rate", [48000, 44100, 16000])
def test_the_microphone_resampler_targets_16k(source_rate: int) -> None:
    result = run_node(
        f"""
        const input = new Float32Array({source_rate});   // exactly one second
        input.fill(0.25);
        const out = api.downsampleTo16k(input, {source_rate});
        return {{ length: out.length, first: out[0], last: out[out.length - 1] }};
        """
    )
    assert result["length"] == 16000
    assert result["first"] == pytest.approx(0.25, abs=1e-3)
    assert result["last"] == pytest.approx(0.25, abs=1e-3)


def test_the_playback_queue_schedules_chunks_in_order() -> None:
    """A fake AudioContext records what the player asked it to do."""
    result = run_node(
        """
        const starts = [];
        let now = 0;
        const context = {
          currentTime: 0,
          destination: {},
          createBuffer: (channels, length, rate) => ({
            duration: length / rate,
            getChannelData: () => new Float32Array(length),
          }),
          createBufferSource: () => {
            const source = { start: (at) => starts.push(at) };
            source.connect = () => {};
            source.buffer = null;
            return {
              set buffer(value) { source.buffer = value; },
              get buffer() { return source.buffer; },
              connect: () => {},
              start: (at) => { starts.push(at); },
            };
          },
        };
        const player = api.createPcmPlayer(context, 0);
        player.push(new Float32Array(1600), 16000);   // 0.1 s
        player.push(new Float32Array(1600), 16000);
        player.push(new Float32Array(1600), 16000);
        return { starts };
        """
    )
    starts = result["starts"]
    assert len(starts) == 3
    assert starts == sorted(starts), "chunks must be scheduled in non-decreasing order"
    assert starts[1] == pytest.approx(0.1, abs=1e-6)    # second chunk follows the first
    assert starts[2] == pytest.approx(0.2, abs=1e-6)


def test_the_widget_exports_the_audio_helpers_it_uses() -> None:
    result = run_node(
        "return { keys: Object.keys(api).sort(), rate: api.MIC_SAMPLE_RATE };"
    )
    for helper in ("downsampleTo16k", "float32ToPcm16", "pcm16ToFloat32", "createPcmPlayer"):
        assert helper in result["keys"]
    assert result["rate"] == 16000


def test_the_widget_wires_capture_and_playback_into_the_socket_path() -> None:
    """Structural, and deliberately narrow: the two calls exist on the live path.

    The arithmetic above is proven by execution; this only asserts that the
    functions are actually reached — a microphone plugged into nothing was the
    original defect, and it would pass every arithmetic test.
    """
    source = WIDGET.read_text(encoding="utf-8")
    assert "function startAudioCapture(ws)" in source
    assert "state.ws.send(encodePipecatAudioFrame(pcm, MIC_SAMPLE_RATE, 1))" in source
    assert "startAudioCapture(ws);" in source                  # called from ws.onopen
    assert "playAgentAudio(decoded);" in source                # called on audio frames
    assert "state.micNode.disconnect()" in source              # and torn down
