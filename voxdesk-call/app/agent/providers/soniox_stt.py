"""Soniox real-time STT with header authentication and endpoint presets (P30).

Pipecat 0.0.94's `SonioxSTTService` sends the API key inside the JSON start message, and it does
not send `endpoint_sensitivity` or `max_endpoint_delay_ms`. Soniox deprecated the start-message key
and refuses a connection that sends its key only there from 15 January 2027. This subclass keeps
Pipecat's frame handling, receive loop and keepalive, and changes only the connection and the
start message:

* the key travels in the WebSocket upgrade as `Authorization: Bearer <key>`;
* the start message carries no `api_key`;
* the endpointing preset is sent as `endpoint_sensitivity` and `max_endpoint_delay_ms`.

Sources: https://docs.soniox.com/api-reference/stt/websocket-api and
https://docs.soniox.com/guides/authentication/websocket-authentication
"""

from __future__ import annotations

import json
from typing import Any

from pipecat.frames.frames import StartFrame
from pipecat.services.soniox import stt as _soniox_stt
from pipecat.services.soniox.stt import SonioxContextObject, SonioxInputParams, SonioxSTTService
from loguru import logger

SONIOX_STT_URL = "wss://stt-rt.soniox.com/transcribe-websocket"


def soniox_auth_headers(api_key: str) -> dict[str, str]:
    """The WebSocket upgrade header that authenticates the connection."""
    key = (api_key or "").strip()
    if not key:
        raise ValueError("Soniox API key is empty")
    return {"Authorization": f"Bearer {key}"}


def soniox_start_message(
    *,
    model: str,
    audio_format: str,
    num_channels: int,
    sample_rate: int | None,
    enable_endpoint_detection: bool,
    language_hints: list[Any] | None,
    context: dict[str, Any] | None,
    enable_speaker_diarization: bool,
    enable_language_identification: bool,
    client_reference_id: str | None,
    endpoint_sensitivity: float | None = None,
    max_endpoint_delay_ms: int | None = None,
) -> dict[str, Any]:
    """The JSON start message. It never contains `api_key`: the key is in the header."""
    message: dict[str, Any] = {
        "model": model,
        "audio_format": audio_format,
        "num_channels": num_channels,
        "enable_endpoint_detection": enable_endpoint_detection,
        "sample_rate": sample_rate,
        "language_hints": language_hints,
        "context": context,
        "enable_speaker_diarization": enable_speaker_diarization,
        "enable_language_identification": enable_language_identification,
        "client_reference_id": client_reference_id,
    }
    if endpoint_sensitivity is not None:
        message["endpoint_sensitivity"] = float(endpoint_sensitivity)
    if max_endpoint_delay_ms is not None:
        message["max_endpoint_delay_ms"] = int(max_endpoint_delay_ms)
    return message


class VoxSonioxSTTService(SonioxSTTService):
    """`SonioxSTTService` with header auth, no key in the start message, and endpoint presets."""

    def __init__(
        self,
        *,
        api_key: str,
        endpoint_sensitivity: float | None = None,
        max_endpoint_delay_ms: int | None = None,
        url: str = SONIOX_STT_URL,
        sample_rate: int | None = None,
        params: SonioxInputParams | None = None,
        vad_force_turn_endpoint: bool = False,
        **kwargs: Any,
    ) -> None:
        super().__init__(
            api_key=api_key,
            url=url,
            sample_rate=sample_rate,
            params=params,
            vad_force_turn_endpoint=vad_force_turn_endpoint,
            **kwargs,
        )
        self._endpoint_sensitivity = endpoint_sensitivity
        self._max_endpoint_delay_ms = max_endpoint_delay_ms

    def start_message(self) -> dict[str, Any]:
        """The start message this service sends after the socket opens."""
        enable_endpoint_detection = not self._vad_force_turn_endpoint
        context = self._params.context
        if isinstance(context, SonioxContextObject):
            context = context.model_dump()
        return soniox_start_message(
            model=self._model_name,
            audio_format=self._params.audio_format,
            num_channels=self._params.num_channels or 1,
            sample_rate=self.sample_rate,
            enable_endpoint_detection=enable_endpoint_detection,
            language_hints=_soniox_stt._prepare_language_hints(self._params.language_hints),
            context=context,
            enable_speaker_diarization=self._params.enable_speaker_diarization,
            enable_language_identification=self._params.enable_language_identification,
            client_reference_id=self._params.client_reference_id,
            endpoint_sensitivity=self._endpoint_sensitivity if enable_endpoint_detection else None,
            max_endpoint_delay_ms=self._max_endpoint_delay_ms
            if enable_endpoint_detection
            else None,
        )

    async def start(self, frame: StartFrame) -> None:
        # Skip Pipecat's SonioxSTTService.start, which sends api_key in the start message, and run
        # the base STTService start. The rest of this method mirrors Pipecat's connection flow.
        await super(SonioxSTTService, self).start(frame)
        if self._websocket:
            return

        # Module-level name, so tests can replace the connection at the same place as before.
        self._websocket = await _soniox_stt.websocket_connect(
            self._url,
            additional_headers=soniox_auth_headers(self._api_key),
        )
        if not self._websocket:
            logger.error(f"Unable to connect to Soniox API at {self._url}")

        await self._websocket.send(json.dumps(self.start_message()))

        if self._websocket and not self._receive_task:
            self._receive_task = self.create_task(self._receive_task_handler())
        if self._websocket and not self._keepalive_task:
            self._keepalive_task = self.create_task(self._keepalive_task_handler())
