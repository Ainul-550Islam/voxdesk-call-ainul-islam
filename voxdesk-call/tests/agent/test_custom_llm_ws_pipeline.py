"""``custom_ws`` inside the real cascaded voice pipeline.

``tests/agent/test_custom_ws_service.py`` proves the socket service on its own:
one ``LLMService``, one frame protocol, one answer. This file proves the other
half, the half a tenant actually depends on — that the *runtime* the voice
pipeline uses selects that service for a ``custom_ws`` tenant and that its
sentences still pass through the output guardrail on their way to TTS.

The seam is deliberately narrow: the answer comes from a local ``websockets``
server in this process (the only thing a test cannot own), and everything else
is production code — ``app.ai.runtime.voice_llm`` for provider selection and
governance, ``Pipeline``, and ``app.agent.pipeline.GovernedSpeech`` as the
guard between the model and the voice.

Nothing here contacts a provider, and no credential is read.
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
    StartFrame,
    TextFrame,
)
from pipecat.pipeline.pipeline import Pipeline
from pipecat.pipeline.runner import PipelineRunner
from pipecat.pipeline.task import PipelineParams, PipelineTask
from pipecat.processors.aggregators.openai_llm_context import OpenAILLMContext
from pipecat.processors.frame_processor import FrameDirection, FrameProcessor

from app.agent.llm_factory import ProviderConfigurationError
from app.agent.pipeline import GovernedSpeech
from app.agent.providers.custom_llm_ws import sign_payload
from app.agent.providers.custom_llm_ws_service import CustomWebSocketLLMService
from app.ai.runtime import voice_llm
from app.core.config import settings
from tests.acd_support import live_call, production

pytestmark = pytest.mark.asyncio


# --------------------------------------------------------------------------- #
# the customer's model (the one thing a test cannot own) and a TTS stand-in
# --------------------------------------------------------------------------- #


class CustomerModel:
    """A tenant-run model server speaking the ``custom_llm_ws`` frame protocol."""

    def __init__(self, sentences: list[str], *, secret: str = "") -> None:
        self.sentences = sentences
        self.secret = secret
        self.received: list[dict] = []

    def _sign(self, payload: dict) -> dict:
        if not self.secret:
            return payload
        return {**payload, "signature": sign_payload(payload, self.secret)}

    async def handle(self, socket) -> None:
        async for raw in socket:
            frame = json.loads(raw)
            self.received.append(frame)
            if frame.get("event") != "response_required":
                continue
            answers = [
                self._sign({"event": "response", "content": sentence, "content_complete": False})
                for sentence in self.sentences[:-1]
            ]
            answers.append(self._sign({"event": "response", "content": self.sentences[-1]}))
            for answer in answers:
                await socket.send(json.dumps(answer))


class TtsSpy(FrameProcessor):
    """Records the text that would have been spoken."""

    def __init__(self) -> None:
        super().__init__()
        self.spoken: list[str] = []
        self.finished = asyncio.Event()

    async def process_frame(self, frame: Frame, direction: FrameDirection) -> None:
        await super().process_frame(frame, direction)
        if isinstance(frame, TextFrame) and getattr(frame, "text", None):
            self.spoken.append(frame.text)
            return
        if isinstance(frame, LLMFullResponseEndFrame):
            self.finished.set()
            return
        await self.push_frame(frame, direction)


@pytest_asyncio.fixture
async def model_server():
    servers = []

    async def start(model: CustomerModel) -> str:
        server = await websockets.serve(model.handle, "127.0.0.1", 0)
        servers.append(server)
        port = server.sockets[0].getsockname()[1]
        return f"ws://127.0.0.1:{port}/llm"

    yield start

    for server in servers:
        server.close()
        await server.wait_closed()


async def _tenant_on_customer_model(db, tenant, url: str, monkeypatch):
    """Point one tenant row at the customer-hosted model, as the UI would."""
    monkeypatch.setattr(settings, "custom_llm_ws_url", url)
    monkeypatch.setattr(settings, "custom_llm_ws_model", "acme-1")
    # `llm_preset` wins over the explicit provider in `llm_factory.resolve`,
    # so a tenant that picks its own model must clear the preset.
    tenant.llm_preset = None
    tenant.llm_provider = "custom_ws"
    tenant.llm_model = "acme-1"
    db.add(tenant)
    await db.commit()
    await db.refresh(tenant)
    environment = await production(db, tenant)
    return await live_call(db, tenant, environment)


async def _run_governed_turn(service, *, blocked: tuple[str, ...] = ()) -> TtsSpy:
    """LLM -> GovernedSpeech -> TTS, the order ``_run_cascaded_agent`` uses."""
    tts = TtsSpy()
    pipeline = Pipeline([service, GovernedSpeech(blocked_substrings=blocked), tts])
    task = PipelineTask(pipeline, params=PipelineParams(enable_metrics=False))
    runner = PipelineRunner(handle_sigint=False, handle_sigterm=False)
    context = OpenAILLMContext(messages=[{"role": "user", "content": "when can I get a refund?"}])

    async def drive() -> None:
        await task.queue_frame(StartFrame())
        await task.queue_frame(LLMContextFrame(context=context))
        await asyncio.wait_for(tts.finished.wait(), timeout=15.0)
        await task.queue_frame(EndFrame())

    await asyncio.gather(runner.run(task), drive())
    return tts


# --------------------------------------------------------------------------- #
# the runtime selects the customer provider
# --------------------------------------------------------------------------- #


async def test_the_governed_runtime_builds_the_customer_provider_from_the_tenant_row(
    db, tenant_a, model_server, monkeypatch
):
    """``voice_llm`` is the only door the cascaded pipeline uses to reach an LLM.

    Building ``CustomWebSocketLLMService`` by hand would prove the class works
    and nothing about whether a tenant can actually select it.
    """
    model = CustomerModel(["Our refund window is thirty days."])
    url = await model_server(model)
    call = await _tenant_on_customer_model(db, tenant_a, url, monkeypatch)

    service, prepared = await voice_llm(db, tenant_a, call, temperature=0.2, max_tokens=200)

    assert isinstance(service, CustomWebSocketLLMService)
    assert prepared.choice.provider == "custom_ws"
    assert prepared.choice.model == "acme-1"
    assert prepared.environment_kind == "production"


async def test_a_turn_answered_by_the_customer_model_reaches_tts(
    db, tenant_a, model_server, monkeypatch
):
    model = CustomerModel(["Our refund window is ", "thirty days."])
    url = await model_server(model)
    call = await _tenant_on_customer_model(db, tenant_a, url, monkeypatch)
    service, _ = await voice_llm(db, tenant_a, call, temperature=0.2, max_tokens=200)

    tts = await _run_governed_turn(service)

    assert "".join(tts.spoken) == "Our refund window is thirty days."
    # One config frame before the first turn, then one response_required per turn.
    events = [frame["event"] for frame in model.received]
    assert events[0] == "config"
    assert events.count("config") == 1
    assert events.count("response_required") == 1
    assert model.received[0]["config"]["model"] == "acme-1"


async def test_the_output_guardrail_sits_between_the_customer_model_and_tts(
    db, tenant_a, model_server, monkeypatch
):
    """A tenant's blocked phrase must stop the sentence even when the customer's
    own model produced it: the guard is downstream of the provider, not part of
    it."""
    model = CustomerModel(["Your refund is guaranteed within thirty days."])
    url = await model_server(model)
    call = await _tenant_on_customer_model(db, tenant_a, url, monkeypatch)
    service, _ = await voice_llm(db, tenant_a, call, temperature=0.2, max_tokens=200)

    tts = await _run_governed_turn(service, blocked=("guaranteed",))

    spoken = "".join(tts.spoken)
    assert "guaranteed" not in spoken.lower()


async def test_a_tenant_without_a_configured_endpoint_never_opens_a_socket(
    db, tenant_a, monkeypatch
):
    monkeypatch.setattr(settings, "custom_llm_ws_url", "")
    tenant_a.llm_preset = None
    tenant_a.llm_provider = "custom_ws"
    tenant_a.llm_model = "acme-1"
    db.add(tenant_a)
    await db.commit()
    environment = await production(db, tenant_a)
    call = await live_call(db, tenant_a, environment)

    with pytest.raises(ProviderConfigurationError):
        await voice_llm(db, tenant_a, call, temperature=0.2, max_tokens=200)


async def test_a_private_endpoint_is_refused_when_production_settings_apply(monkeypatch):
    """A public build must not be pointed at 127.0.0.1 by a tenant setting."""
    monkeypatch.setattr(settings, "custom_llm_ws_url", "ws://127.0.0.1:9/llm")
    monkeypatch.setattr(
        type(settings), "is_production", property(lambda self: True), raising=False
    )

    from app.agent import llm_factory

    with pytest.raises(Exception) as excinfo:
        llm_factory.build_llm("custom_ws", model="acme-1")
    message = str(excinfo.value).lower()
    # Refused by the URL validator: a plaintext scheme in a production build, or
    # the private host behind it. Either refusal is correct; a connection is not.
    assert "wss" in message or "private" in message


async def test_the_customer_provider_cannot_be_selected_by_a_preset(
    db, tenant_a, monkeypatch
):
    """``custom_ws`` is a per-tenant endpoint, not a model preset.

    Nothing a client sends may switch a tenant onto someone's own endpoint: the
    preset table is closed, and the endpoint only comes from deployment config.
    """
    from app.agent.llm_factory import PRESETS
    from app.ai.models import PolicyDenied
    from app.ai.routing import select_for_runtime
    from app.ai.gateway import load_policy

    assert all(choice.provider != "custom_ws" for choice in PRESETS.values())

    tenant_a.llm_preset = None
    tenant_a.llm_provider = "custom_ws"
    tenant_a.llm_model = "acme-1"
    db.add(tenant_a)
    await db.commit()
    await db.refresh(tenant_a)
    policy = await load_policy(db, tenant_a.id)

    # A client asking for a preset cannot move a custom-model tenant off its own
    # endpoint, and cannot move anyone onto it either.
    with pytest.raises(PolicyDenied):
        select_for_runtime(tenant_a, policy, requested_preset="natural")
