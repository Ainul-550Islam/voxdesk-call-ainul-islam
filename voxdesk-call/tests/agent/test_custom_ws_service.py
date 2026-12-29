"""PART-1 / P0 — ``custom_ws`` answers a pipeline turn through a real socket.

The “customer model” is a local ``websockets`` server in this process, speaking
the frame protocol in ``app.agent.providers.custom_llm_ws``. So the test covers
the whole path — ``build_llm`` -> service -> socket -> frames -> ``LLMTextFrame``
— with only the model itself faked, which is the one thing a test cannot own.

Before this phase ``AdapterLLMService`` was a pass-through ``FrameProcessor``
that never called a model: selecting the customer-hosted provider produced a
call with no answer at all. That is what these tests pin down.
"""
from __future__ import annotations

import asyncio
import json

import pytest
import pytest_asyncio
import websockets
from pipecat.frames.frames import (
    EndFrame,
    Frame,
    LLMContextFrame,
    LLMFullResponseEndFrame,
    LLMTextFrame,
    StartFrame,
)
from pipecat.pipeline.pipeline import Pipeline
from pipecat.pipeline.runner import PipelineRunner
from pipecat.pipeline.task import PipelineParams, PipelineTask
from pipecat.processors.aggregators.openai_llm_context import OpenAILLMContext
from pipecat.processors.frame_processor import FrameDirection, FrameProcessor

from app.agent.providers.custom_llm_ws import sign_payload
from app.agent.providers.custom_llm_ws_service import CustomWebSocketLLMService


class Collector(FrameProcessor):
    """Sink that records what the service actually emitted."""

    def __init__(self) -> None:
        super().__init__()
        self.texts: list[str] = []
        self.finished = asyncio.Event()

    async def process_frame(self, frame: Frame, direction: FrameDirection) -> None:
        await super().process_frame(frame, direction)
        if isinstance(frame, LLMTextFrame):
            self.texts.append(frame.text)
            return
        if isinstance(frame, LLMFullResponseEndFrame):
            self.finished.set()
            return
        # Everything else (StartFrame above all) must keep flowing: the task
        # waits for StartFrame to reach the sink before it starts.
        await self.push_frame(frame, direction)


class FakeModel:
    """A customer's model server: records what it received, answers on cue."""

    def __init__(self, script=None, *, secret: str = "") -> None:
        self.received: list[dict] = []
        self.connections = 0
        self.secret = secret
        self._script = script or self._default_script
        self._server = None

    @staticmethod
    def _default_script(frame: dict) -> list[dict]:
        return [
            {"event": "response", "content": "Our refund window is ", "content_complete": False},
            {"event": "response", "content": "thirty days."},
        ]

    def _sign(self, payload: dict) -> dict:
        if not self.secret:
            return payload
        return {**payload, "signature": sign_payload(payload, self.secret)}

    async def handle(self, socket) -> None:
        """Answer every inbound frame.

        The loop keeps reading while it answers, which is what makes the tool
        round trip work: the service writes `tool_call_result` back on the same
        socket, and the script below turns that frame into the model's next
        `response`.
        """
        self.connections += 1
        async for raw in socket:
            frame = json.loads(raw)
            self.received.append(frame)
            for answer in self._script(frame):
                await socket.send(json.dumps(self._sign(answer)))


@pytest_asyncio.fixture
async def model_server():
    servers = []

    async def start(model: FakeModel) -> str:
        server = await websockets.serve(model.handle, "127.0.0.1", 0)
        servers.append(server)
        port = server.sockets[0].getsockname()[1]
        return f"ws://127.0.0.1:{port}/llm"

    yield start

    for server in servers:
        server.close()
        await server.wait_closed()


async def _run_turn(service, *, messages=None, timeout: float = 10.0):
    collector = Collector()
    pipeline = Pipeline([service, collector])
    task = PipelineTask(pipeline, params=PipelineParams(enable_metrics=False))
    runner = PipelineRunner(handle_sigint=False, handle_sigterm=False)

    context = OpenAILLMContext(messages=messages or [{"role": "user", "content": "hi"}])

    async def drive():
        await task.queue_frame(StartFrame())
        await task.queue_frame(LLMContextFrame(context=context))
        await asyncio.wait_for(collector.finished.wait(), timeout=timeout)
        await task.queue_frame(EndFrame())

    await asyncio.gather(runner.run(task), drive())
    return collector


# --------------------------------------------------------------------------- #
# the answering path
# --------------------------------------------------------------------------- #


async def test_a_turn_is_answered_by_the_customers_model(model_server):
    model = FakeModel()
    url = await model_server(model)
    service = CustomWebSocketLLMService(url=url, allow_private_hosts=True)

    collector = await _run_turn(service)

    assert "".join(collector.texts) == "Our refund window is thirty days."
    # `config` is sent once, before the first turn; then one response_required.
    events = [frame["event"] for frame in model.received]
    assert events[0] == "config"
    assert events[1] == "response_required"
    assert events.count("config") == 1
    transcript = model.received[1]["transcript"]
    assert transcript == [{"role": "user", "content": "hi"}]


async def test_the_config_frame_carries_the_model_and_the_tools(model_server):
    model = FakeModel()
    url = await model_server(model)
    service = CustomWebSocketLLMService(
        url=url,
        model="acme-policy-7b",
        voice_id="voice-1",
        transcript_id="call-42",
        variables={"customer_name": "Rahim"},
        tools=({"name": "get_price", "description": "price of a product"},),
        allow_private_hosts=True,
    )

    await _run_turn(service)

    config = model.received[0]["config"]
    assert config["model"] == "acme-policy-7b"
    assert config["transcript_id"] == "call-42"
    assert config["variables"] == {"customer_name": "Rahim"}
    assert config["tools"][0]["name"] == "get_price"


async def test_a_tool_call_from_the_model_runs_the_registered_function(model_server):
    ran: list[dict] = []

    async def get_price(params):
        ran.append(params.arguments)
        await params.result_callback({"price": "99 BDT"})

    def script(frame: dict) -> list[dict]:
        if frame.get("event") == "config":
            return []
        if frame.get("event") == "response_required":
            return [
                {
                    "event": "tool_call",
                    "call": {"id": "call-1", "name": "get_price", "arguments": {"sku": "A1"}},
                }
            ]
        if frame.get("event") == "tool_call_result":
            return [{"event": "response", "content": "It costs 99 taka."}]
        return []

    model = FakeModel(script=script)
    url = await model_server(model)
    service = CustomWebSocketLLMService(url=url, allow_private_hosts=True)
    service.register_function("get_price", get_price)

    collector = await _run_turn(service)

    assert ran == [{"sku": "A1"}]
    assert "".join(collector.texts) == "It costs 99 taka."
    results = [f for f in model.received if f.get("event") == "tool_call_result"]
    assert len(results) == 1
    assert results[0]["call_id"] == "call-1"
    assert "99" in results[0]["content"]


# --------------------------------------------------------------------------- #
# failure behaviour
# --------------------------------------------------------------------------- #


async def test_a_silent_model_fails_the_turn_instead_of_leaving_the_caller_in_silence(
    model_server,
):
    model = FakeModel(script=lambda frame: [])
    url = await model_server(model)
    service = CustomWebSocketLLMService(
        url=url, first_token_timeout_s=0.2, allow_private_hosts=True
    )
    context = OpenAILLMContext(messages=[{"role": "user", "content": "hello"}])

    with pytest.raises(Exception) as error:
        await asyncio.wait_for(service._process_context(context), timeout=5)

    assert "did not answer" in str(error.value)


async def test_an_unsigned_frame_is_refused_when_a_secret_is_configured(model_server):
    model = FakeModel()  # sends no signature
    url = await model_server(model)
    service = CustomWebSocketLLMService(
        url=url, secret="shared-secret", first_token_timeout_s=0.3,
        allow_private_hosts=True,
    )
    context = OpenAILLMContext(messages=[{"role": "user", "content": "hello"}])

    with pytest.raises(Exception) as error:
        await asyncio.wait_for(service._process_context(context), timeout=5)

    assert "signature" in str(error.value)


async def test_a_signed_frame_is_accepted(model_server):
    model = FakeModel(secret="shared-secret")
    url = await model_server(model)
    service = CustomWebSocketLLMService(
        url=url, secret="shared-secret", allow_private_hosts=True
    )

    collector = await _run_turn(service)

    assert "".join(collector.texts) == "Our refund window is thirty days."


async def test_an_unreachable_endpoint_fails_before_any_audio_is_promised():
    service = CustomWebSocketLLMService(
        url="ws://127.0.0.1:9/llm", allow_private_hosts=True
    )
    context = OpenAILLMContext(messages=[{"role": "user", "content": "hello"}])

    with pytest.raises(Exception) as error:
        await asyncio.wait_for(service._process_context(context), timeout=30)

    assert "could not be opened" in str(error.value)


# --------------------------------------------------------------------------- #
# the factory
# --------------------------------------------------------------------------- #


def test_build_llm_constructs_the_customer_provider(monkeypatch):
    from app.agent import llm_factory
    from app.core.config import settings

    monkeypatch.setattr(settings, "custom_llm_ws_url", "wss://llm.acme.example/llm")
    service = llm_factory.build_llm("custom_ws", model="acme-1")
    assert isinstance(service, CustomWebSocketLLMService)


def test_build_llm_refuses_the_provider_when_no_endpoint_is_configured(monkeypatch):
    from app.agent import llm_factory
    from app.core.config import settings
    from app.agent.llm_factory import ProviderConfigurationError

    monkeypatch.setattr(settings, "custom_llm_ws_url", "")
    with pytest.raises(ProviderConfigurationError):
        llm_factory.build_llm("custom_ws", model="acme-1")


def test_the_service_is_not_used_as_a_fallback_target():
    """A missing OpenAI key must never silently route a transcript to the
    customer's own endpoint, or to anyone else's."""
    from app.agent.llm_factory import FALLBACK_ORDER, SUPPORTED_PROVIDERS

    assert "custom_ws" in SUPPORTED_PROVIDERS
    assert "custom_ws" not in FALLBACK_ORDER
