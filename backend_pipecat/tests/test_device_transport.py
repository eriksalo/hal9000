"""A simulated xiaozhi device talking to the real device server and transport.

The cloud services are replaced by a pipeline stage that answers the device's
microphone audio with a tone, so this runs anywhere Pipecat and PyAV are installed.
"""

from __future__ import annotations

import asyncio
import json
import math
import time

import pytest

pytest.importorskip("pipecat")
pytest.importorskip("av")

import aiohttp  # noqa: E402
import numpy as np  # noqa: E402
from pipecat.frames.frames import (  # noqa: E402
    EndFrame,
    Frame,
    InputAudioRawFrame,
    InterruptionFrame,
    TTSAudioRawFrame,
    TTSStartedFrame,
    TTSStoppedFrame,
)
from pipecat.pipeline.pipeline import Pipeline  # noqa: E402
from pipecat.pipeline.runner import PipelineRunner  # noqa: E402
from pipecat.pipeline.task import PipelineParams, PipelineTask  # noqa: E402
from pipecat.processors.frame_processor import FrameDirection, FrameProcessor  # noqa: E402

from hal.config import HALConfig, LLMConfig, ServerConfig, apply_headless  # noqa: E402
from hal.device.eye_link import EyeLinks
from hal.device.firmware import FirmwareStore  # noqa: E402
from hal.device.opus import OpusDecoder, OpusEncoder  # noqa: E402
from hal.device.registry import DeviceRegistry  # noqa: E402
from hal.device.server import DEVICE_PATH, OTA_PATH, start_device_server  # noqa: E402
from hal.state import HALState  # noqa: E402

TOKEN = "test-token"
OUT_RATE = 24000
REPLY_SECS = 1.2
FRAMES_BEFORE_REPLY = 5


def tone(sample_rate: int, secs: float, hz: float = 440.0) -> bytes:
    t = np.arange(int(sample_rate * secs)) / sample_rate
    return (np.sin(2 * math.pi * hz * t) * 12000).astype(np.int16).tobytes()


class ToneReplier(FrameProcessor):
    """Stands in for STT -> LLM -> TTS: after a few mic frames, say a tone."""

    def __init__(self) -> None:
        super().__init__()
        self.heard_bytes = 0
        self.interruptions = 0
        self._mic_frames = 0

    async def process_frame(self, frame: Frame, direction: FrameDirection) -> None:
        await super().process_frame(frame, direction)
        if isinstance(frame, InputAudioRawFrame):
            self.heard_bytes += len(frame.audio)
            self._mic_frames += 1
            if self._mic_frames == FRAMES_BEFORE_REPLY:
                await self._reply()
            return
        if isinstance(frame, InterruptionFrame):
            self.interruptions += 1
        await self.push_frame(frame, direction)

    def rearm(self) -> None:
        self._mic_frames = 0

    async def _reply(self) -> None:
        audio = tone(OUT_RATE, REPLY_SECS)
        step = OUT_RATE * 2 // 10  # 100 ms pieces, as a streaming TTS would send
        await self.push_frame(TTSStartedFrame())
        for start in range(0, len(audio), step):
            await self.push_frame(TTSAudioRawFrame(audio=audio[start : start + step], sample_rate=OUT_RATE, num_channels=1))
        await self.push_frame(TTSStoppedFrame())


class FakeSession:
    def __init__(self, transport) -> None:
        self.replier = ToneReplier()
        self.task = PipelineTask(
            Pipeline([transport.input(), self.replier, transport.output()]),
            params=PipelineParams(audio_in_sample_rate=16000, audio_out_sample_rate=OUT_RATE),
        )
        self.end_reason: str | None = None

    async def run(self) -> None:
        await PipelineRunner(handle_sigint=False).run(self.task)

    async def end(self, reason: str) -> None:
        self.end_reason = reason
        await self.task.queue_frame(EndFrame())


class FakeContext:
    """The slice of AppContext the device server uses."""

    def __init__(self, registry_path) -> None:
        self.devices = DeviceRegistry(registry_path)
        self.firmware = FirmwareStore(None)
        self.eye_links = EyeLinks()
        base = HALConfig(llm=LLMConfig(api_key="sk-test"), server=ServerConfig(device_token=TOKEN), default_person="Erik")
        self.config = apply_headless(base)
        self.state = HALState()
        self.session: FakeSession | None = None
        self.sessions: list[FakeSession] = []
        self.started_with: list[tuple[str, str]] = []
        self._task: asyncio.Task | None = None
        self.camera = None

    def wake_person_name(self) -> str:
        return self.config.default_person

    async def start_conversation(self, person_name: str, *, transport, opening: str = "presence") -> bool:
        if self.session is not None:
            return False
        self.session = FakeSession(transport)
        self.sessions.append(self.session)
        self.started_with.append((person_name, opening))
        self._task = asyncio.create_task(self._run(self.session))
        return True

    async def _run(self, session: FakeSession) -> None:
        try:
            await session.run()
        finally:
            self.session = None

    async def end_conversation(self, reason: str) -> None:
        if self.session:
            await self.session.end(reason)

    async def wait_for_session(self) -> None:
        if self._task:
            await self._task


class FakeDevice:
    """Speaks the device side of the protocol over a real WebSocket."""

    def __init__(self, ws: aiohttp.ClientWebSocketResponse) -> None:
        self.ws = ws
        self.encoder = OpusEncoder(16000, 60)
        self.decoder = OpusDecoder(OUT_RATE)
        self.server_hello: dict = {}

    async def hello(self, features: dict | None = None) -> dict:
        await self.ws.send_str(
            json.dumps(
                {
                    "type": "hello",
                    "version": 1,
                    "features": features or {},
                    "transport": "websocket",
                    "audio_params": {"format": "opus", "sample_rate": 16000, "channels": 1, "frame_duration": 60},
                }
            )
        )
        self.server_hello = json.loads((await self.ws.receive(timeout=5)).data)
        return self.server_hello

    async def speak(self, frames: int = 8) -> None:
        await self.ws.send_str(json.dumps({"type": "listen", "state": "start", "mode": "auto"}))
        for packet in self.encoder.encode(tone(16000, frames * 0.06, hz=300)):
            await self.ws.send_bytes(packet)
            await asyncio.sleep(0.01)

    async def collect_reply(self, *, abort_after: int | None = None, timeout: float = 10.0) -> tuple[list[dict], bytes]:
        """Everything from ``tts start`` through ``tts stop``: (JSON messages, decoded PCM)."""
        messages: list[dict] = []
        pcm = bytearray()
        packets = 0
        started = False
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            message = await self.ws.receive(timeout=deadline - time.monotonic())
            if message.type == aiohttp.WSMsgType.TEXT:
                body = json.loads(message.data)
                messages.append(body)
                if body.get("type") == "tts" and body.get("state") == "start":
                    started = True
                elif body.get("type") == "tts" and body.get("state") == "stop":
                    return messages, bytes(pcm)
            elif message.type == aiohttp.WSMsgType.BINARY:
                assert started, "audio arrived before tts start"
                pcm += self.decoder.decode(message.data)
                packets += 1
                if abort_after is not None and packets == abort_after:
                    await self.ws.send_str(json.dumps({"type": "abort"}))
            else:
                raise AssertionError(f"socket closed mid-reply: {message.type}")
        raise AssertionError("no tts stop before the timeout")


async def _wait_closed(ws: aiohttp.ClientWebSocketResponse, timeout: float = 10.0) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        message = await ws.receive(timeout=deadline - time.monotonic())
        if message.type in (aiohttp.WSMsgType.CLOSE, aiohttp.WSMsgType.CLOSING, aiohttp.WSMsgType.CLOSED):
            return
    raise AssertionError("socket was not closed")


async def _pair(http: aiohttp.ClientSession, base: str, ctx: FakeContext, device_id: str) -> None:
    """Walk an unknown device through pairing, as the firmware does at boot."""
    headers = {"Device-Id": device_id, "Client-Id": "11111111-2222-4333-8444-555555555555"}
    body = {"application": {"version": "2.5.4"}, "board": {"name": "esp32-s3-touch-amoled-1.75"}}
    async with http.post(base + OTA_PATH, headers=headers, json=body) as response:
        offer = await response.json()
    assert "websocket" not in offer, "an unknown device must not be given the token"
    code = offer["activation"]["code"]
    assert len(code) == 6 and code.isdigit() and code in offer["activation"]["message"]
    assert offer["firmware"] == {"version": "2.5.4", "url": ""}
    async with http.post(base + OTA_PATH + "activate", headers=headers, json={}) as response:
        assert response.status == 202
    assert [p["device_id"] for p in ctx.devices.pending()] == [device_id.lower()]
    assert "code" not in ctx.devices.pending()[0]

    assert ctx.devices.approve_code("000000" if code != "000000" else "111111") is None
    assert ctx.devices.approve_code(code) == device_id.lower()

    async with http.post(base + OTA_PATH + "activate", headers=headers, json={}) as response:
        assert response.status == 200
    async with http.post(base + OTA_PATH, headers=headers, json=body) as response:
        settings = await response.json()
    assert "activation" not in settings and "mqtt" not in settings
    assert settings["websocket"] == {"url": base.replace("http://", "ws://") + DEVICE_PATH, "token": TOKEN}
    assert settings["server_time"]["timestamp"] > 1_700_000_000_000


async def _scenario(registry_path) -> None:
    ctx = FakeContext(registry_path)
    runner = await start_device_server(ctx, "127.0.0.1", 0)
    port = runner.addresses[0][1]
    base = f"http://127.0.0.1:{port}"
    url = base + DEVICE_PATH
    auth = {"Authorization": f"Bearer {TOKEN}", "Protocol-Version": "1", "Device-Id": "aa:bb:cc:dd:ee:ff"}
    try:
        async with aiohttp.ClientSession() as http:
            # No token, wrong token: refused before any WebSocket exists.
            for headers in ({}, {"Authorization": "Bearer nope"}):
                with pytest.raises(aiohttp.WSServerHandshakeError) as refused:
                    await http.ws_connect(url, headers=headers)
                assert refused.value.status == 401
            assert not ctx.sessions

            # The right token is not enough: the device must have been paired.
            with pytest.raises(aiohttp.WSServerHandshakeError) as refused:
                await http.ws_connect(url, headers=auth)
            assert refused.value.status == 403
            await _pair(http, base, ctx, auth["Device-Id"].upper())
            assert DeviceRegistry(registry_path).is_approved(auth["Device-Id"])  # survives a restart

            async with http.ws_connect(url, headers=auth) as ws:
                device = FakeDevice(ws)
                hello = await device.hello()
                assert hello["type"] == "hello" and hello["transport"] == "websocket" and hello["session_id"]
                assert hello["audio_params"]["sample_rate"] == OUT_RATE
                assert ctx.started_with == [("Erik", "wake")]
                session = ctx.sessions[0]

                # A full turn: mic audio in, paced reply out between tts start and stop.
                await device.speak()
                began = time.monotonic()
                messages, pcm = await device.collect_reply()
                elapsed = time.monotonic() - began
                assert session.replier.heard_bytes >= FRAMES_BEFORE_REPLY * 960 * 2
                seconds = len(pcm) / (2 * OUT_RATE)
                assert REPLY_SECS - 0.1 <= seconds <= REPLY_SECS + 0.2, seconds
                assert np.abs(np.frombuffer(pcm, dtype=np.int16)).max() > 6000  # it is the tone, not silence
                assert elapsed >= REPLY_SECS - 0.5, f"reply was not paced ({elapsed:.2f}s)"

                # Barge-in from the device: abort cuts the reply short.
                session.replier.rearm()
                await device.speak()
                _, cut = await device.collect_reply(abort_after=3)
                assert len(cut) / (2 * OUT_RATE) < REPLY_SECS - 0.4
                assert session.replier.interruptions >= 1

                # While one device is talking, another is refused.
                async with http.ws_connect(url, headers=auth) as second:
                    await FakeDevice(second).hello()
                    await _wait_closed(second)
                assert len(ctx.sessions) == 1

                # HAL ends the conversation: the device's socket closes.
                await ctx.end_conversation("goodbye")
                await _wait_closed(ws)
            await asyncio.wait_for(ctx.wait_for_session(), timeout=10)
            assert ctx.session is None

            # The device hangs up: HAL's conversation ends.
            async with http.ws_connect(url, headers=auth) as ws:
                await FakeDevice(ws).hello(features={"hal_eye": True})
                eye = json.loads((await ws.receive(timeout=5)).data)
                assert eye["type"] == "hal_eye" and eye["payload"]["mode"] == "eye"
                second_session = ctx.sessions[1]
            await asyncio.wait_for(ctx.wait_for_session(), timeout=15)
            assert second_session.end_reason == "device_disconnected"
            assert ctx.session is None
    finally:
        await runner.cleanup()


def test_device_conversation_end_to_end(tmp_path):
    asyncio.run(asyncio.wait_for(_scenario(tmp_path / "devices.json"), timeout=90))
