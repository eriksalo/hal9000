"""The WebSocket endpoint devices connect to, on its own port.

    GET /xiaozhi/v1/   (WebSocket; ``Authorization: Bearer <DEVICE_TOKEN>``)

It is separate from the status server so a public tunnel can be pointed at this
port alone: the dashboard and status API never share a listener with it.

One connection is one conversation. The device connects when it hears its wake
word (or its button is pressed); HAL ends the conversation by closing the socket,
which returns the device to idle.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import time
import uuid
from typing import TYPE_CHECKING

from aiohttp import WSMsgType, web
from loguru import logger

from hal.device.protocol import (
    DeviceHello,
    emotion_message,
    eye_message,
    output_sample_rate,
    parse_hello,
    server_hello,
    stt_message,
    token_ok,
    tts_message,
)
from hal.device.transport import DeviceLink, DeviceTransport
from hal.display_stream import TICK_SECS, DisplayStream
from hal.state import HALState

if TYPE_CHECKING:
    from hal.app import AppContext

DEVICE_PATH = "/xiaozhi/v1/"
HELLO_TIMEOUT_SECS = 10.0
# The firmware treats the channel as dead after 120 s without a message from the
# server, and Cloudflare drops a socket idle for 100 s. Stay well inside both.
KEEPALIVE_SECS = 30.0
MAX_MESSAGE_BYTES = 64 * 1024
# WebSocket close codes
CLOSE_PROTOCOL_ERROR = 1002
CLOSE_TRY_AGAIN_LATER = 1013


def create_device_app(ctx: "AppContext") -> web.Application:
    app = web.Application()
    app["ctx"] = ctx
    app.add_routes([web.get(DEVICE_PATH, _device_ws), web.get(DEVICE_PATH.rstrip("/"), _device_ws)])
    return app


async def start_device_server(ctx: "AppContext", host: str, port: int) -> web.AppRunner:
    runner = web.AppRunner(create_device_app(ctx), access_log=None)
    await runner.setup()
    await web.TCPSite(runner, host, port).start()
    logger.info(f"Device server listening on ws://{host}:{port}{DEVICE_PATH}")
    return runner


async def _read_hello(ws: web.WebSocketResponse, header_version: str | None) -> DeviceHello | None:
    try:
        message = await ws.receive(timeout=HELLO_TIMEOUT_SECS)
    except asyncio.TimeoutError:
        return None
    if message.type != WSMsgType.TEXT:
        return None
    return parse_hello(message.data, header_version=header_version)


async def _device_ws(request: web.Request) -> web.StreamResponse:
    ctx: AppContext = request.app["ctx"]
    config = ctx.config
    if not token_ok(request.headers.get("Authorization"), config.server.device_token):
        logger.warning(f"Device connection from {request.remote} rejected: bad or missing token")
        return web.Response(status=401, text="unauthorized")

    device_id = request.headers.get("Device-Id", "unknown")
    ws = web.WebSocketResponse(max_msg_size=MAX_MESSAGE_BYTES)
    await ws.prepare(request)

    hello = await _read_hello(ws, request.headers.get("Protocol-Version"))
    if hello is None:
        logger.warning(f"Device {device_id}: no usable hello; closing")
        await ws.close(code=CLOSE_PROTOCOL_ERROR, message=b"expected hello")
        return ws

    out_rate = output_sample_rate(config.audio.output_sample_rate)
    link = DeviceLink(ws, hello, out_sample_rate=out_rate, device_id=device_id)
    await ws.send_str(json.dumps(server_hello(uuid.uuid4().hex, sample_rate=out_rate, frame_ms=link.frame_ms)))

    person = config.default_person
    if not await ctx.start_conversation(person, transport=DeviceTransport(link), opening="wake"):
        logger.info(f"Device {device_id}: HAL is busy; refusing")
        await ws.close(code=CLOSE_TRY_AGAIN_LATER, message=b"busy")
        return ws
    session = ctx.session
    logger.info(
        f"Device {device_id} connected (protocol v{hello.version}, hal_eye={hello.hal_eye}); talking to {person}"
    )

    reader = asyncio.create_task(link.read(), name="hal-device-reader")
    mirror = asyncio.create_task(_mirror_state(link, ctx.state), name="hal-device-mirror")
    finished = asyncio.create_task(ctx.wait_for_session(), name="hal-device-session")
    try:
        await asyncio.wait({reader, finished}, return_when=asyncio.FIRST_COMPLETED)
        if not finished.done():
            logger.info(f"Device {device_id} disconnected; ending the conversation")
            if ctx.session is session:
                await ctx.end_conversation("device_disconnected")
            await asyncio.wait({finished}, timeout=30)
    finally:
        for task in (reader, mirror, finished):
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await task
        await link.close()
        logger.info(f"Device {device_id}: connection closed")
    return ws


async def _mirror_state(link: DeviceLink, state: HALState) -> None:
    """Keep the device's screen in step with HAL, and the connection alive.

    HAL firmware gets the full eye stream (same messages as the big eye). Any
    firmware gets the emotion, what HAL heard, and what HAL is saying, in the
    stock xiaozhi messages.
    """
    stream = DisplayStream(state) if link.hello.hal_eye else None
    last_emotion: str | None = None
    last_emotion_at = 0.0
    last_heard = state.last_user_text
    last_said = state.last_hal_text
    while link.open:
        now = time.monotonic()
        if stream is not None:
            for message in stream.messages(now):
                await link.send_json(eye_message(message))
        emotion = state.display_payload()["emotion"]
        if emotion != last_emotion or now - last_emotion_at >= KEEPALIVE_SECS:
            last_emotion, last_emotion_at = emotion, now
            await link.send_json(emotion_message(emotion))
        if state.last_user_text != last_heard:
            last_heard = state.last_user_text
            if last_heard:
                await link.send_json(stt_message(last_heard))
        if state.last_hal_text != last_said:
            last_said = state.last_hal_text
            if last_said:
                await link.send_json(tts_message("sentence_start", last_said))
        await asyncio.sleep(TICK_SECS)
