"""The WebSocket endpoint devices connect to, on its own port.

    POST /xiaozhi/ota/           configuration: the WebSocket URL and token for an
                                 approved device, a pairing code for an unknown one
    POST /xiaozhi/ota/activate   202 while a pairing waits for approval, 200 once approved
    GET  /xiaozhi/v1/            WebSocket; ``Authorization: Bearer <DEVICE_TOKEN>``
    POST /camera/v1/frame        one JPEG from the device's camera board (same bearer
                                 token); the reply says when to send the next. With an
                                 X-Camera-Error header and no body: why there is none
    GET  /hal/eye/v1/            the eye's own standing WebSocket (hal/device/eye_link.py)
    GET  /firmware/<board>.bin   the image an approved device was told to update to

A new device is approved by typing the code it shows into the LAN dashboard.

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
from collections.abc import Callable
from datetime import datetime
from typing import TYPE_CHECKING
from zoneinfo import ZoneInfo

from aiohttp import WSMsgType, web
from loguru import logger

from hal.device.eye_link import EYE_PATH, eye_ws
from hal.device.firmware import FIRMWARE_PATH
from hal.device.protocol import (
    DeviceHello,
    board_name_of,
    emotion_message,
    eye_message,
    firmware_version_of,
    ota_config,
    ota_pairing,
    output_sample_rate,
    parse_hello,
    server_hello,
    stt_message,
    token_ok,
    tts_message,
)
from hal.device.registry import normalize_device_id
from hal.device.transport import DeviceLink, DeviceTransport
from hal.device.volume import DeviceVolume
from hal.display_stream import TICK_SECS, DisplayStream
from hal.state import HALState

if TYPE_CHECKING:
    from hal.app import AppContext

DEVICE_PATH = "/xiaozhi/v1/"
OTA_PATH = "/xiaozhi/ota/"
CAMERA_FRAME_PATH = "/camera/v1/frame"
MAX_FRAME_BYTES = 512 * 1024  # an 800x600 JPEG is 30-80 kB
HELLO_TIMEOUT_SECS = 10.0
# The firmware treats the channel as dead after 120 s without a message from the
# server, and Cloudflare drops a socket idle for 100 s. Stay well inside both.
KEEPALIVE_SECS = 30.0
MAX_MESSAGE_BYTES = 64 * 1024
# WebSocket close codes
CLOSE_PROTOCOL_ERROR = 1002
CLOSE_TRY_AGAIN_LATER = 1013


def create_device_app(ctx: "AppContext") -> web.Application:
    app = web.Application(client_max_size=MAX_FRAME_BYTES)
    app["ctx"] = ctx
    app.add_routes(
        [
            web.get(DEVICE_PATH, _device_ws),
            web.get(DEVICE_PATH.rstrip("/"), _device_ws),
            web.get(EYE_PATH, eye_ws),
            web.post(OTA_PATH, _ota),
            web.post(OTA_PATH.rstrip("/"), _ota),
            web.post(OTA_PATH + "activate", _ota_activate),
            web.post(CAMERA_FRAME_PATH, _camera_frame),
            web.get(FIRMWARE_PATH + "{board}.bin", _firmware),
        ]
    )
    return app


def websocket_url(request: web.Request, configured: str) -> str:
    """The URL a device should connect to: configured, or the way it reached us."""
    if configured:
        return configured
    return f"{'wss' if _is_https(request) else 'ws'}://{request.host}{DEVICE_PATH}"


def _is_https(request: web.Request) -> bool:
    return request.headers.get("X-Forwarded-Proto", request.scheme).split(",")[0].strip() == "https"


def firmware_url(request: web.Request, board: str) -> str:
    return f"{'https' if _is_https(request) else 'http'}://{request.host}{FIRMWARE_PATH}{board}.bin"


def _timezone_offset_mins(timezone: str) -> int:
    try:
        offset = datetime.now(ZoneInfo(timezone)).utcoffset()
    except Exception:
        offset = None
    return int(offset.total_seconds() // 60) if offset else 0


async def _ota(request: web.Request) -> web.Response:
    """Configuration for an approved device; a pairing code for anyone else."""
    ctx: AppContext = request.app["ctx"]
    config = ctx.config
    devices = ctx.devices
    device_id = request.headers.get("Device-Id")
    if devices is None or not device_id:
        return web.json_response({"error": "Device-Id required"}, status=400)
    try:
        body = await request.json()
    except ValueError:
        body = {}
    common = {
        "now_ms": int(time.time() * 1000),
        "timezone_offset_mins": _timezone_offset_mins(config.timezone),
        "firmware_version": firmware_version_of(body),
    }
    if devices.is_approved(device_id):
        running, board = common["firmware_version"], board_name_of(body)
        devices.note_seen(device_id, ip=request.remote, firmware=running)
        offered = ctx.firmware.offer(device_id, board=board, running=running)
        if offered:
            common |= {"firmware_version": offered, "firmware_url": firmware_url(request, board)}
        url = websocket_url(request, config.server.device_public_url)
        return web.json_response(ota_config(websocket_url=url, token=config.server.device_token, **common))
    pairing = devices.pairing_for(device_id, board=board_name_of(body))
    if pairing is None:
        return web.json_response({"error": "cannot pair right now"}, status=503)
    return web.json_response(ota_pairing(code=pairing.code, challenge=pairing.challenge, **common))


async def _ota_activate(request: web.Request) -> web.Response:
    """The device polls this while it shows its pairing code."""
    ctx: AppContext = request.app["ctx"]
    devices = ctx.devices
    device_id = request.headers.get("Device-Id")
    if devices is None or not device_id:
        return web.json_response({"error": "Device-Id required"}, status=400)
    if devices.is_approved(device_id):
        return web.json_response({"message": "Device activated"})
    return web.json_response({"message": "Waiting for approval on the HAL dashboard"}, status=202)


async def _firmware(request: web.Request) -> web.StreamResponse:
    ctx: AppContext = request.app["ctx"]
    path = ctx.firmware.image_for(request.match_info["board"])
    if path is None:
        return web.json_response({"error": "no such firmware"}, status=404)
    logger.info(f"Sending {path.name} to {request.remote}")
    return web.FileResponse(path, headers={"Content-Type": "application/octet-stream"})


async def _camera_frame(request: web.Request) -> web.Response:
    """One frame from the camera board; the reply paces the next one."""
    ctx: AppContext = request.app["ctx"]
    if not token_ok(request.headers.get("Authorization"), ctx.config.server.device_token):
        logger.warning(f"Camera frame from {request.remote} rejected: bad or missing token")
        return web.json_response({"error": "unauthorized"}, status=401)
    push = getattr(ctx.camera, "push_jpeg", None)
    if push is None:
        return web.json_response({"error": "remote camera is not enabled (CAMERA_TYPE=remote)"}, status=503)
    device_id = request.headers.get("Device-Id")
    problem = request.headers.get("X-Camera-Error")
    if problem:
        ctx.camera.report_problem(problem, device_id=device_id)
        return web.json_response({"interval_ms": ctx.camera_interval_ms()})
    data = await request.read()
    if not data:
        return web.json_response({"error": "empty body"}, status=400)
    if not await asyncio.to_thread(push, data, device_id=device_id):
        logger.warning(f"Camera frame from {device_id or request.remote} is not a JPEG ({len(data)} bytes)")
        return web.json_response({"error": "not a decodable JPEG"}, status=400)
    return web.json_response({"interval_ms": ctx.camera_interval_ms()})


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
    if ctx.devices is not None and not ctx.devices.is_approved(device_id):
        logger.warning(f"Device {device_id} has the token but is not approved; rejected")
        return web.Response(status=403, text="device not approved")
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

    # A face the camera recognises beats the configured default partner.
    person = ctx.wake_person_name()
    if not await ctx.start_conversation(person, transport=DeviceTransport(link), opening="wake"):
        logger.info(f"Device {device_id}: HAL is busy; refusing")
        await ws.close(code=CLOSE_TRY_AGAIN_LATER, message=b"busy")
        return ws
    session = ctx.session
    volume = getattr(ctx, "volume", None)
    if isinstance(volume, DeviceVolume):
        await volume.attach(link.send_json)
    if ctx.devices is not None:
        ctx.devices.note_seen(device_id, ip=request.remote)
        ctx.devices.set_talking(device_id, True)
    logger.info(
        f"Device {device_id} connected (protocol v{hello.version}, hal_eye={hello.hal_eye}); talking to {person}"
    )

    reader = asyncio.create_task(link.read(), name="hal-device-reader")
    mirror = asyncio.create_task(_mirror_state(link, ctx.state, has_eye_link=lambda: normalize_device_id(device_id) in ctx.eye_links), name="hal-device-mirror")
    finished = asyncio.create_task(ctx.wait_for_session(), name="hal-device-session")
    try:
        await asyncio.wait({reader, finished}, return_when=asyncio.FIRST_COMPLETED)
        if not finished.done():
            logger.info(f"Device {device_id} disconnected; ending the conversation")
            if ctx.session is session:
                await ctx.end_conversation("device_disconnected")
            await asyncio.wait({finished}, timeout=30)
    finally:
        if isinstance(volume, DeviceVolume):
            volume.detach()
        if ctx.devices is not None:
            ctx.devices.set_talking(device_id, False)
        for task in (reader, mirror, finished):
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await task
        await link.close()
        logger.info(f"Device {device_id}: connection closed")
    return ws


async def _mirror_state(
    link: DeviceLink, state: HALState, *, has_eye_link: Callable[[], bool] = lambda: False
) -> None:
    """Keep the device's screen in step with HAL, and the connection alive.

    HAL firmware gets the full eye stream (same messages as the big eye), unless
    it already has it over its own eye link. Any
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
                if not has_eye_link():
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
