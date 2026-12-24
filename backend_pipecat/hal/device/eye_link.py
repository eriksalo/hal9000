"""The mini's standing connection for its eye, separate from conversations.

    GET /hal/eye/v1/    WebSocket; same bearer token and approval as a conversation

The conversation socket only exists while HAL is talking with someone, so
without this one the dashboard could not reach the eye, nor could HAL tell it
that someone is in view. HAL sends the eye stream (``hal.display_stream``) and:

    {"blank_after": 300}   screen off after this long with nobody seen and no wake word; 0 = never
    {"seen": true}         somebody is in view (repeated while they are)
    {"restart": true}      reboot, which also checks for new firmware
    {"wake_tune": {"threshold": 0.2, "phrases": [{"text", "phonemes"?}]}}
                           try other wake phrases until the next restart
    {"play_test": true}    hear the recording just sent as binary messages (16 kHz mono
                           s16le) as if it came from the microphone, to test the wake word

The device hears the wake word itself and decides when to turn its screen off. It reports, every
second or two, ``{"fps", "blinks", "flicks", "asleep", "wake_s", "seen_s", ...}``.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import math
import time
from typing import TYPE_CHECKING

from aiohttp import WSMsgType, web
from loguru import logger

from hal.device.protocol import token_ok
from hal.device.registry import normalize_device_id
from hal.display_stream import TICK_SECS, DisplayStream

if TYPE_CHECKING:
    from hal.app import AppContext

EYE_PATH = "/hal/eye/v1/"
SEEN_EVERY_SECS = 2.0
MAX_REPORT_BYTES = 4096
TEST_CHUNK_BYTES = 2048
MAX_TEST_AUDIO_BYTES = 16000 * 2 * 6  # what the device has room for


class EyeLinks:
    """The eyes connected right now, by device id."""

    def __init__(self) -> None:
        self._links: dict[str, web.WebSocketResponse] = {}

    def __contains__(self, device_id: str) -> bool:
        return device_id in self._links

    def add(self, device_id: str, ws: web.WebSocketResponse) -> web.WebSocketResponse | None:
        """Register a link; returns the older one it replaces, if any."""
        old = self._links.get(device_id)
        self._links[device_id] = ws
        return old

    def remove(self, device_id: str, ws: web.WebSocketResponse) -> None:
        if self._links.get(device_id) is ws:
            del self._links[device_id]

    async def restart(self, device_id: str) -> bool:
        ws = self._links.get(device_id)
        if ws is None or ws.closed:
            return False
        await ws.send_str(json.dumps({"restart": True}))
        return True

    async def tune_wake_word(self, device_id: str, tuning: dict) -> bool:
        """Try other wake phrases or another threshold, until the device restarts."""
        ws = self._links.get(device_id)
        if ws is None or ws.closed:
            return False
        await ws.send_str(json.dumps({"wake_tune": tuning}))
        return True

    async def play_test_audio(self, device_id: str, pcm: bytes) -> bool:
        """Have the device hear a recording as if its microphone had picked it up."""
        ws = self._links.get(device_id)
        if ws is None or ws.closed:
            return False
        for start in range(0, len(pcm), TEST_CHUNK_BYTES):
            await ws.send_bytes(pcm[start : start + TEST_CHUNK_BYTES])
        await ws.send_str(json.dumps({"play_test": True}))
        return True


def parse_report(text: str) -> dict | None:
    """A device's report: a flat object of finite numbers and booleans, or ``None``."""
    try:
        report = json.loads(text)
    except ValueError:
        return None
    if not isinstance(report, dict):
        return None
    return {
        str(k): v
        for k, v in list(report.items())[:24]
        if isinstance(v, (bool, int)) or (isinstance(v, float) and math.isfinite(v))
    }


async def eye_ws(request: web.Request) -> web.StreamResponse:
    ctx: AppContext = request.app["ctx"]
    if not token_ok(request.headers.get("Authorization"), ctx.config.server.device_token):
        logger.warning(f"Eye link from {request.remote} rejected: bad or missing token")
        return web.Response(status=401, text="unauthorized")
    device_id = normalize_device_id(request.headers.get("Device-Id"))
    if ctx.devices is None or not ctx.devices.is_approved(device_id):
        return web.Response(status=403, text="device not approved")
    ws = web.WebSocketResponse(heartbeat=10.0, max_msg_size=MAX_REPORT_BYTES)
    await ws.prepare(request)
    old = ctx.eye_links.add(device_id, ws)
    if old is not None:
        with contextlib.suppress(Exception):
            await asyncio.wait_for(old.close(), timeout=1.0)
    logger.info(f"Eye link from {device_id} at {request.remote}")
    sender = asyncio.create_task(_send(ctx, ws), name="hal-eye-link")
    try:
        async for message in ws:
            if message.type != WSMsgType.TEXT:
                continue
            report = parse_report(message.data)
            if report is not None:
                _note_report(ctx, device_id, request.remote, report)
    finally:
        ctx.eye_links.remove(device_id, ws)
        sender.cancel()
        with contextlib.suppress(asyncio.CancelledError, Exception):
            await sender
        logger.info(f"Eye link from {device_id} closed")
    return ws


def _note_report(ctx: "AppContext", device_id: str, remote: str | None, report: dict) -> None:
    was_asleep = ctx.state.eye_stats.get("asleep")
    ctx.state.eye_stats = {**report, "at": time.time()}
    ctx.devices.note_seen(device_id, ip=remote)
    asleep = report.get("asleep")
    if asleep is not None and was_asleep is not None and asleep != was_asleep:
        logger.info("Eye screen off: no wake word and nobody in view" if asleep else "Eye screen on again")


async def _send(ctx: "AppContext", ws: web.WebSocketResponse) -> None:
    stream = DisplayStream(ctx.state)
    try:
        await ws.send_str(json.dumps({"blank_after": ctx.config.server.eye_blank_secs}))
        last_seen_sent = float("-inf")
        while not ws.closed:
            now = time.monotonic()
            for message in stream.messages(now):
                await ws.send_str(json.dumps(message, separators=(",", ":")))
            if now - last_seen_sent >= SEEN_EVERY_SECS and now - ctx.state.face_seen_at < SEEN_EVERY_SECS:
                last_seen_sent = now
                await ws.send_str('{"seen":true}')
            await asyncio.sleep(TICK_SECS)
    except (ConnectionError, RuntimeError) as exc:  # peer vanished mid-send
        logger.debug(f"Eye link send failed: {exc}")
