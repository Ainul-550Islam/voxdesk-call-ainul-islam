"""Pipecat service for a customer-hosted LLM over WebSocket.

This is the transport half of ``app.agent.providers.custom_llm_ws``: that module
owns the frame contract (builders, parser, signatures, reconnect policy); this
one owns the socket and the Pipecat plumbing, so the protocol stays testable
without a network and the service stays small enough to read.

Why it lives behind ``build_llm("custom_ws", ...)`` rather than beside it: the
live pipeline asks the governed factory for *a* Pipecat LLM service. Registering
this as a provider means provider policy, the circuit breaker, the timeout
budget, the token meter and the failover wrapper keep working unchanged — a
customer-hosted model is not a special case for the call path, only for the
transport.
"""
from __future__ import annotations

import asyncio
import json
import uuid
from typing import Any

import websockets
from pipecat.frames.frames import (
    Frame,
    LLMContextFrame,
    LLMFullResponseEndFrame,
    LLMFullResponseStartFrame,
    LLMMessagesFrame,
    LLMTextFrame,
)
from pipecat.processors.aggregators.llm_response import (
    LLMAssistantAggregatorParams,
    LLMUserAggregatorParams,
)
from pipecat.processors.aggregators.openai_llm_context import OpenAILLMContext
from pipecat.processors.frame_processor import FrameDirection
from pipecat.services.llm_service import (
    FunctionCallFromLLM,
    FunctionCallParams,
    LLMService,
)
from pipecat.services.openai.llm import (
    OpenAIAssistantContextAggregator,
    OpenAIContextAggregatorPair,
    OpenAIUserContextAggregator,
)

from app.agent.providers.custom_llm_ws import (
    FIRST_TOKEN_TIMEOUT_S,
    CustomLlmProtocolError,
    FirstTokenWatchdog,
    ReconnectPolicy,
    ServerFrame,
    parse_signed_server_frame,
    response_required_frame,
    tool_call_result_frame,
    transcript_from_messages,
    update_only_frame,
    validate_custom_llm_ws_url,
)
from app.core.logging import log


class CustomWebSocketLLMService(LLMService):
    """One websocket per call, one ``response_required`` per assistant turn.

    Failure behaviour, in the order a caller experiences it:

    * the socket will not open -> ``CustomLlmProtocolError`` before any audio is
      promised, so the pipeline's failover path can take over;
    * the first token does not arrive within ``first_token_timeout_s`` ->
      the turn is abandoned rather than leaving the caller in silence;
    * a frame does not parse or does not verify -> the turn fails closed; an
      unauthenticated frame is never spoken to a customer;
    * the server closes mid-turn -> the partial text already pushed is kept
      (TTS has started) and the turn ends normally.
    """

    def __init__(
        self,
        *,
        url: str,
        secret: str = "",
        model: str = "customer-model",
        voice_id: str = "",
        transcript_id: str = "",
        variables: dict[str, Any] | None = None,
        tools: tuple[dict[str, Any], ...] = (),
        first_token_timeout_s: float = FIRST_TOKEN_TIMEOUT_S,
        turn_timeout_s: float = 20.0,
        reconnect: ReconnectPolicy | None = None,
        allow_private_hosts: bool = False,
        **kwargs: Any,
    ) -> None:
        super().__init__(**kwargs)
        self._url = validate_custom_llm_ws_url(url, allow_private_hosts=allow_private_hosts)
        self._secret = secret or ""
        self._model = model
        self._voice_id = voice_id
        self._transcript_id = transcript_id or uuid.uuid4().hex
        self._variables = dict(variables or {})
        self._tools = tuple(tools)
        self._first_token_timeout_s = max(0.1, float(first_token_timeout_s))
        self._turn_timeout_s = max(1.0, float(turn_timeout_s))
        self._reconnect = reconnect or ReconnectPolicy()
        self._socket: Any = None
        self._send_lock = asyncio.Lock()
        self._tool_results: dict[str, tuple[asyncio.Event, str]] = {}
        self._skip_tts = False

    # ------------------------------------------------------------- interface --

    @property
    def provider(self) -> str:  # read by the pipeline's log line and the meter
        return "custom_ws"

    def can_generate_metrics(self) -> bool:
        return True

    def create_context_aggregator(
        self,
        context: OpenAILLMContext,
        *,
        user_params: LLMUserAggregatorParams = LLMUserAggregatorParams(),
        assistant_params: LLMAssistantAggregatorParams = LLMAssistantAggregatorParams(),
    ) -> OpenAIContextAggregatorPair:
        """Same message shape as OpenAI, because the wire protocol speaks it."""
        context.set_llm_adapter(self.get_llm_adapter())
        return OpenAIContextAggregatorPair(
            _user=OpenAIUserContextAggregator(context, params=user_params),
            _assistant=OpenAIAssistantContextAggregator(context, params=assistant_params),
        )

    # -------------------------------------------------------------- transport --

    async def _connect(self) -> Any:
        attempt = 1
        last_error: Exception | None = None
        while not self._reconnect.exhausted(attempt):
            try:
                socket = await websockets.connect(
                    self._url,
                    open_timeout=max(2.0, self._first_token_timeout_s * 2),
                    close_timeout=2.0,
                    max_size=2 * 1024 * 1024,
                )
            except Exception as exc:  # transport failure of any shape
                last_error = exc
                delay = self._reconnect.delay_for(attempt)
                log.warning(
                    "custom_ws.connect_retry",
                    attempt=attempt,
                    delay_s=delay,
                    error=type(exc).__name__,
                )
                await asyncio.sleep(delay)
                attempt += 1
                continue
            log.info("custom_ws.connected", model=self._model)
            return socket
        raise CustomLlmProtocolError(
            f"the customer LLM socket could not be opened after "
            f"{self._reconnect.max_attempts} attempts"
        ) from last_error

    async def _socket_or_connect(self) -> Any:
        if self._socket is None:
            self._socket = await self._connect()
            await self._send(self._socket, self._config_frame())
        return self._socket

    def _config_frame(self) -> dict[str, Any]:
        return {
            "event": "config",
            "config": {
                "model": self._model,
                "voice_id": self._voice_id,
                "transcript_id": self._transcript_id,
                "tools": list(self._tools),
                "variables": self._variables,
                "response_timeout_ms": int(self._first_token_timeout_s * 1000),
            },
        }

    async def _send(self, socket: Any, frame: dict[str, Any]) -> None:
        async with self._send_lock:
            await socket.send(json.dumps(frame, separators=(",", ":")))

    async def _close(self) -> None:
        socket, self._socket = self._socket, None
        if socket is None:
            return
        try:
            await socket.close()
        except Exception:  # closing a dead socket is not an error worth failing
            log.debug("custom_ws.close_failed", exc_info=True)

    # ----------------------------------------------------------- frame intake --

    def register_function(
        self,
        function_name: str | None,
        handler: Any,
        start_callback: Any = None,
        *,
        cancel_on_interruption: bool = True,
    ) -> None:
        """Register a tool, capturing its result so it can go back on the wire.

        Pipecat's result callback *broadcasts* a ``FunctionCallResultFrame``
        downstream and upstream; the service that triggered the call never sees
        its own broadcast. This protocol needs the result on the socket before
        the model's turn continues, so the handler is wrapped: the result is
        captured for :meth:`_handle_tool_call` and then forwarded to Pipecat's
        own callback, so the assistant aggregator and the pipeline's tool
        bookkeeping behave exactly as they do for a hosted provider.
        """

        async def capturing(params: FunctionCallParams) -> None:
            async def result_callback(result: Any, *, properties: Any = None) -> None:
                waiter = self._tool_results.get(params.tool_call_id)
                if waiter is not None:
                    event, box = waiter
                    box["result"] = result
                    event.set()
                await params.result_callback(result, properties=properties)

            await handler(
                FunctionCallParams(
                    function_name=params.function_name,
                    tool_call_id=params.tool_call_id,
                    arguments=params.arguments,
                    llm=params.llm,
                    context=params.context,
                    result_callback=result_callback,
                )
            )

        super().register_function(
            function_name,
            capturing,
            start_callback,
            cancel_on_interruption=cancel_on_interruption,
        )

    async def process_frame(self, frame: Frame, direction: FrameDirection) -> None:
        await super().process_frame(frame, direction)

        context = None
        if isinstance(frame, LLMContextFrame):
            context = frame.context
        elif isinstance(frame, OpenAILLMContext):
            context = frame
        elif isinstance(frame, LLMMessagesFrame):
            context = OpenAILLMContext.from_messages(frame.messages)
        else:
            await self.push_frame(frame, direction)
            return

        try:
            await self.push_frame(LLMFullResponseStartFrame())
            await self.start_processing_metrics()
            await self._process_context(context)
        except CustomLlmProtocolError as exc:
            # Fail the turn loudly but never leave the pipeline wedged: the
            # failover wrapper sees a provider error and can switch models.
            log.error("custom_ws.turn_failed", error=str(exc)[:300])
            raise
        finally:
            await self.stop_processing_metrics()
            await self.push_frame(LLMFullResponseEndFrame())

    async def _process_context(self, context: Any) -> None:
        messages = context.get_messages() if hasattr(context, "get_messages") else []
        transcript = transcript_from_messages(messages)
        socket = await self._socket_or_connect()

        response_id = uuid.uuid4().hex
        if transcript:
            await self._send(
                socket,
                response_required_frame(response_id=response_id, transcript=transcript),
            )
        else:
            await self._send(socket, update_only_frame(transcript=transcript))

        watchdog = FirstTokenWatchdog(self._first_token_timeout_s)
        await self.start_ttfb_metrics()
        first = True
        try:
            while True:
                timeout = (
                    self._first_token_timeout_s if first else self._turn_timeout_s
                )
                try:
                    raw = await asyncio.wait_for(socket.recv(), timeout=timeout)
                except asyncio.TimeoutError:
                    if first:
                        raise CustomLlmProtocolError(
                            "the customer model did not answer within "
                            f"{self._first_token_timeout_s:g}s"
                        ) from None
                    break

                frame = self._parse(raw)
                if frame is None:
                    continue

                if frame.name == "tool_call":
                    await self.stop_ttfb_metrics()
                    first = False
                    await self._handle_tool_call(socket, context, frame)
                    watchdog.start()
                    continue

                if frame.name == "end_call":
                    log.info("custom_ws.end_call", reason=str(frame.payload.get("reason") or ""))
                    break

                content = frame.content
                if content:
                    if watchdog.on_token() == "failover":
                        raise CustomLlmProtocolError(
                            "the customer model missed its first-token budget"
                        )
                    await self.stop_ttfb_metrics()
                    first = False
                    await self.push_frame(LLMTextFrame(content))
                if frame.complete:
                    break
        finally:
            await self.stop_ttfb_metrics()

    def _parse(self, raw: str | bytes) -> ServerFrame | None:
        try:
            return parse_signed_server_frame(raw, secret=self._secret)
        except CustomLlmProtocolError as exc:
            if isinstance(exc, CustomLlmProtocolError) and "signature" in str(exc):
                # A frame we cannot authenticate is dropped, not spoken.
                log.error("custom_ws.frame_rejected", reason=str(exc)[:200])
                raise
            log.warning("custom_ws.frame_ignored", reason=str(exc)[:200])
            return None

    async def _handle_tool_call(self, socket: Any, context: Any, frame: ServerFrame) -> None:
        call = frame.tool_call
        call_id = str(call.get("id") or uuid.uuid4().hex)
        name = str(call.get("name") or "")
        arguments = call.get("arguments") if isinstance(call.get("arguments"), dict) else {}
        timeout_s = float(call.get("timeout_seconds") or 10.0)
        if not name:
            await self._send(
                socket,
                tool_call_result_frame(
                    call_id=call_id, content="", error="tool call had no name"
                ),
            )
            return

        event, box = asyncio.Event(), {}
        self._tool_results[call_id] = (event, box)
        await self.run_function_calls(
            [
                FunctionCallFromLLM(
                    context=context,
                    tool_call_id=call_id,
                    function_name=name,
                    arguments=arguments,
                )
            ]
        )
        try:
            await asyncio.wait_for(event.wait(), timeout=timeout_s)
            result = box.get("result")
            payload = result if isinstance(result, str) else json.dumps(result, default=str)
            await self._send(socket, tool_call_result_frame(call_id=call_id, content=payload[:4000]))
        except asyncio.TimeoutError:
            await self._send(
                socket,
                tool_call_result_frame(
                    call_id=call_id,
                    content="",
                    error="the tool did not answer in time",
                ),
            )
        finally:
            self._tool_results.pop(call_id, None)

    # --------------------------------------------------------------- lifecycle --

    async def run_inference(self, context: Any) -> str | None:
        """One out-of-pipeline completion, used by tests and by post-call tools."""
        messages = context.get_messages() if hasattr(context, "get_messages") else []
        transcript = transcript_from_messages(messages)
        socket = await self._socket_or_connect()
        await self._send(
            socket,
            response_required_frame(response_id=uuid.uuid4().hex, transcript=transcript),
        )
        chunks: list[str] = []
        try:
            while True:
                raw = await asyncio.wait_for(socket.recv(), timeout=self._turn_timeout_s)
                frame = parse_signed_server_frame(raw, secret=self._secret)
                if frame.name in {"response"}:
                    chunks.append(frame.content)
                    if frame.complete:
                        break
                elif frame.name == "end_call":
                    break
        except asyncio.TimeoutError:
            return None
        return "".join(chunks).strip() or None

    async def stop(self, frame: Any) -> None:
        await self._close()
        await super().stop(frame)

    async def cancel(self, frame: Any) -> None:
        await self._close()
        await super().cancel(frame)


__all__ = ["CustomWebSocketLLMService"]
