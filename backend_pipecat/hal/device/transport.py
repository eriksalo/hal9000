"""Pipecat transport for a xiaozhi-protocol device on a WebSocket.

:class:`DeviceLink` owns the socket: it decodes the device's Opus to PCM,
encodes HAL's PCM to Opus, and turns control messages into callbacks. The
input/output transports plug that into a pipeline. One link is one conversation.

Needs Pipecat >= 1.19 (``BaseOutputTransport.write_frame`` receives the bot
started/stopped speaking frames, which map to the device's ``tts`` messages).
"""

from __future__ import annotations

import asyncio
import json
import time
from collections.abc import Awaitable, Callable
from typing import Any

from aiohttp import WSMsgType, web
from loguru import logger
from pipecat.frames.frames import (
    BotStartedSpeakingFrame,
    BotStoppedSpeakingFrame,
    CancelFrame,
    EndFrame,
    Frame,
    InputAudioRawFrame,
    OutputAudioRawFrame,
    StartFrame,
)
from pipecat.transports.base_input import BaseInputTransport
from pipecat.transports.base_output import BaseOutputTransport
from pipecat.transports.base_transport import BaseTransport, TransportParams

from hal.device.opus import OpusDecoder, OpusEncoder
from hal.device.protocol import (
    DEFAULT_FRAME_MS,
    DEVICE_SAMPLE_RATE,
    DeviceHello,
    pack_audio,
    parse_json,
    tts_message,
    unpack_audio,
)

# Audio sent ahead of real time at the start of each utterance, so network
# jitter does not underrun the device's playback queue.
PREBUFFER_SECS = 0.18

AudioCallback = Callable[[bytes], Awaitable[None]]
EventCallback = Callable[[], Awaitable[None]]


class DeviceLink:
    """One connected device: its socket, codecs and protocol state."""

    def __init__(
        self,
        ws: web.WebSocketResponse,
        hello: DeviceHello,
        *,
        out_sample_rate: int,
        frame_ms: int = DEFAULT_FRAME_MS,
        device_id: str = "",
    ):
        self.ws = ws
        self.hello = hello
        self.device_id = device_id
        self.in_sample_rate = DEVICE_SAMPLE_RATE
        self.out_sample_rate = out_sample_rate
        self.frame_ms = frame_ms
        self.listen_mode: str | None = None
        self.on_audio: AudioCallback | None = None
        self.on_abort: EventCallback | None = None
        self._decoder = OpusDecoder(self.in_sample_rate)
        self._encoder = OpusEncoder(out_sample_rate, frame_ms)
        self._send_lock = asyncio.Lock()
        self._opened_at = time.monotonic()

    @property
    def open(self) -> bool:
        return not self.ws.closed

    async def send_json(self, message: dict[str, Any]) -> bool:
        return await self._send(json.dumps(message))

    async def send_pcm(self, pcm: bytes) -> bool:
        """Encode and send PCM at ``out_sample_rate``; False once the device is gone."""
        timestamp_ms = int((time.monotonic() - self._opened_at) * 1000)
        for packet in self._encoder.encode(pcm):
            if not await self._send(pack_audio(self.hello.version, packet, timestamp_ms=timestamp_ms)):
                return False
        return True

    async def _send(self, payload: str | bytes) -> bool:
        if not self.open:
            return False
        try:
            async with self._send_lock:
                if isinstance(payload, str):
                    await self.ws.send_str(payload)
                else:
                    await self.ws.send_bytes(payload)
        except (ConnectionError, RuntimeError) as exc:
            logger.debug(f"Device {self.device_id}: send failed ({exc.__class__.__name__})")
            return False
        return True

    async def read(self) -> None:
        """Pump messages from the device until it disconnects."""
        async for message in self.ws:
            if message.type == WSMsgType.BINARY:
                await self._on_binary(message.data)
            elif message.type == WSMsgType.TEXT:
                await self._on_text(message.data)
            elif message.type == WSMsgType.ERROR:
                logger.warning(f"Device {self.device_id}: socket error {self.ws.exception()}")
                break

    async def _on_binary(self, data: bytes) -> None:
        if self.on_audio is None:
            return  # pipeline not started yet; nothing is listening
        packet = unpack_audio(self.hello.version, data)
        if packet is None:
            return
        pcm = self._decoder.decode(packet)
        if pcm:
            await self.on_audio(pcm)

    async def _on_text(self, text: str) -> None:
        message = parse_json(text)
        if not message:
            return
        kind = message.get("type")
        if kind == "listen":
            state = message.get("state")
            if state == "start":
                self.listen_mode = str(message.get("mode") or "auto")
            logger.debug(f"Device {self.device_id}: listen {state} mode={message.get('mode')} text={message.get('text')}")
        elif kind == "abort":
            logger.info(f"Device {self.device_id}: abort ({message.get('reason') or 'button'})")
            if self.on_abort is not None:
                await self.on_abort()
        elif kind == "mcp":
            # The answer to a command HAL sent (hal/device/volume.py).
            payload = message.get("payload")
            if isinstance(payload, dict) and "error" in payload:
                logger.warning(f"Device {self.device_id}: command failed: {payload['error']}")
            else:
                logger.info(f"Device {self.device_id}: command done")
        else:
            logger.debug(f"Device {self.device_id}: ignoring message type {kind!r}")

    async def close(self) -> None:
        if not self.ws.closed:
            try:
                await self.ws.close()
            except (ConnectionError, RuntimeError):
                pass


class DeviceInputTransport(BaseInputTransport):
    """Feeds the device's microphone into the pipeline."""

    def __init__(self, link: DeviceLink, params: TransportParams, **kwargs):
        super().__init__(params, **kwargs)
        self._link = link

    async def start(self, frame: StartFrame):
        await super().start(frame)
        self._link.on_audio = self._on_audio
        self._link.on_abort = self._on_abort
        await self.set_transport_ready(frame)

    async def stop(self, frame: EndFrame):
        self._detach()
        await super().stop(frame)

    async def cancel(self, frame: CancelFrame):
        self._detach()
        await super().cancel(frame)

    def _detach(self) -> None:
        self._link.on_audio = None
        self._link.on_abort = None

    async def _on_audio(self, pcm: bytes) -> None:
        await self.push_audio_frame(
            InputAudioRawFrame(audio=pcm, sample_rate=self._link.in_sample_rate, num_channels=1)
        )

    async def _on_abort(self) -> None:
        """The person cut HAL off at the device (button, or wake word while it spoke)."""
        await self.broadcast_interruption()


class DeviceOutputTransport(BaseOutputTransport):
    """Sends HAL's voice to the device, paced as the device will play it."""

    def __init__(self, link: DeviceLink, params: TransportParams, **kwargs):
        super().__init__(params, **kwargs)
        self._link = link
        self._speaking = False
        self._send_interval = link.frame_ms / 1000
        self._next_send_time = 0.0

    async def start(self, frame: StartFrame):
        await super().start(frame)
        await self.set_transport_ready(frame)

    async def stop(self, frame: EndFrame):
        await super().stop(frame)
        await self._end_speech()
        await self._link.close()

    async def cancel(self, frame: CancelFrame):
        await super().cancel(frame)
        await self._end_speech()
        await self._link.close()

    async def write_frame(self, frame: Frame) -> bool:
        if isinstance(frame, OutputAudioRawFrame):
            return await self._write_audio(frame)
        if isinstance(frame, BotStartedSpeakingFrame):
            await self._begin_speech()
        elif isinstance(frame, BotStoppedSpeakingFrame):
            await self._end_speech()
        return True

    async def _begin_speech(self) -> None:
        if self._speaking:
            return
        self._speaking = True
        self._next_send_time = time.monotonic() - PREBUFFER_SECS
        await self._link.send_json(tts_message("start"))

    async def _end_speech(self) -> None:
        if not self._speaking:
            return
        self._speaking = False
        await self._link.send_json(tts_message("stop"))

    async def _write_audio(self, frame: OutputAudioRawFrame) -> bool:
        if not self._link.open:
            return False
        if not self._speaking:
            return True  # the device only plays between tts start and stop
        if not await self._link.send_pcm(frame.audio):
            return False
        await self._pace(len(frame.audio))
        return True

    async def _pace(self, num_bytes: int) -> None:
        """Sleep so audio leaves at the rate the device plays it."""
        duration = num_bytes / (2 * self.sample_rate) if self.sample_rate else self._send_interval
        delay = self._next_send_time - time.monotonic()
        if delay > 0:
            await asyncio.sleep(delay)
        self._next_send_time = max(self._next_send_time, time.monotonic() - PREBUFFER_SECS) + duration


class DeviceTransport(BaseTransport):
    """A conversation with one xiaozhi-protocol device."""

    def __init__(self, link: DeviceLink):
        super().__init__(input_name="device-in", output_name="device-out")
        self.link = link
        params = TransportParams(
            audio_in_enabled=True,
            audio_in_sample_rate=link.in_sample_rate,
            audio_in_channels=1,
            audio_out_enabled=True,
            audio_out_sample_rate=link.out_sample_rate,
            audio_out_channels=1,
            # One Opus frame per chunk the output transport hands to write_frame.
            audio_out_10ms_chunks=link.frame_ms // 10,
        )
        self._input = DeviceInputTransport(link, params, name=self._input_name)
        self._output = DeviceOutputTransport(link, params, name=self._output_name)

    def input(self) -> DeviceInputTransport:
        return self._input

    def output(self) -> DeviceOutputTransport:
        return self._output
