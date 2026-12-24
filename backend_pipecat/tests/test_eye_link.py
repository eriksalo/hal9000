"""The eye's own connection: dashboard clicks reach it, and it learns who is in view."""

import asyncio
import json
import time
from types import SimpleNamespace

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from hal.config import HALConfig, LLMConfig, ServerConfig, apply_headless
from hal.device.eye_link import EYE_PATH, EyeLinks, eye_ws, parse_report
from hal.device.registry import DeviceRegistry
from hal.state import HALState

DEVICE = "aa:bb:cc:dd:ee:ff"
HEADERS = {"Authorization": "Bearer secret", "Device-Id": DEVICE.upper()}


def make_ctx(tmp_path) -> SimpleNamespace:
    config = apply_headless(
        HALConfig(llm=LLMConfig(api_key="k"), server=ServerConfig(device_token="secret", eye_blank_secs=300))
    )
    return SimpleNamespace(
        config=config,
        state=HALState(),
        devices=DeviceRegistry(tmp_path / "devices.json", preapproved=(DEVICE,)),
        eye_links=EyeLinks(),
    )


def run(ctx, steps) -> None:
    async def go() -> None:
        app = web.Application()
        app["ctx"] = ctx
        app.router.add_get(EYE_PATH, eye_ws)
        async with TestClient(TestServer(app)) as client:
            await asyncio.wait_for(steps(client), timeout=10)

    asyncio.run(go())


async def receive_until(ws, key: str) -> dict:
    while True:
        message = json.loads((await ws.receive(timeout=5)).data)
        if key in message:
            return message


def test_dashboard_override_and_sight_reach_an_idle_eye(tmp_path):
    ctx = make_ctx(tmp_path)

    async def steps(client) -> None:
        async with client.ws_connect(EYE_PATH, headers=HEADERS) as ws:
            assert await receive_until(ws, "blank_after") == {"blank_after": 300}
            assert await receive_until(ws, "dbg") == {"dbg": {}}
            ctx.state.eye_debug = {"state": "speaking"}
            assert await receive_until(ws, "dbg") == {"dbg": {"state": "speaking"}}
            ctx.state.fire_eye_action("blink")
            assert await receive_until(ws, "act") == {"act": "blink"}
            ctx.state.face_seen_at = time.monotonic()
            assert await receive_until(ws, "seen") == {"seen": True}
            assert DEVICE in ctx.eye_links
            assert await ctx.eye_links.restart(DEVICE)
            assert await receive_until(ws, "restart") == {"restart": True}
            assert await ctx.eye_links.update_assets(DEVICE)
            assert await receive_until(ws, "update_assets") == {"update_assets": True}

    run(ctx, steps)


def test_reports_become_eye_stats(tmp_path):
    ctx = make_ctx(tmp_path)

    async def steps(client) -> None:
        async with client.ws_connect(EYE_PATH, headers=HEADERS) as ws:
            await ws.send_str("not json")
            await ws.send_str(json.dumps({"fps": 12, "asleep": True, "note": "text is dropped"}))
            while not ctx.state.eye_stats:
                await asyncio.sleep(0.01)
        assert ctx.state.eye_stats["fps"] == 12 and ctx.state.eye_stats["asleep"] is True
        assert "note" not in ctx.state.eye_stats
        while DEVICE in ctx.eye_links:
            await asyncio.sleep(0.01)
        assert not await ctx.eye_links.restart(DEVICE)

    run(ctx, steps)


@pytest.mark.parametrize(
    "headers, status",
    [({"Device-Id": DEVICE}, 401), ({"Authorization": "Bearer secret", "Device-Id": "11:22:33:44:55:66"}, 403)],
)
def test_strangers_are_refused(tmp_path, headers, status):
    async def steps(client) -> None:
        assert (await client.get(EYE_PATH, headers=headers)).status == status

    run(make_ctx(tmp_path), steps)


def test_a_reconnect_replaces_the_old_link_and_survives_its_close(tmp_path):
    ctx = make_ctx(tmp_path)

    async def steps(client) -> None:
        first = await client.ws_connect(EYE_PATH, headers=HEADERS)
        await receive_until(first, "blank_after")
        async with client.ws_connect(EYE_PATH, headers=HEADERS) as second:
            await receive_until(second, "blank_after")
            await first.close()
            await asyncio.sleep(0.1)
            assert DEVICE in ctx.eye_links

    run(ctx, steps)


def test_parse_report_rejects_what_is_not_a_report():
    assert parse_report("[1]") is None
    assert parse_report('{"a": 1.5, "b": NaN, "c": [1]}') == {"a": 1.5}


def test_a_recording_reaches_the_device_whole_and_then_plays(tmp_path):
    ctx = make_ctx(tmp_path)
    pcm = bytes(range(256)) * 20

    async def steps(client) -> None:
        assert not await ctx.eye_links.play_test_audio(DEVICE, pcm)
        async with client.ws_connect(EYE_PATH, headers=HEADERS) as ws:
            await receive_until(ws, "blank_after")
            assert await ctx.eye_links.play_test_audio(DEVICE, pcm)
            received = b""
            while True:
                message = await ws.receive(timeout=5)
                if isinstance(message.data, bytes):
                    received += message.data
                elif "play_test" in message.data:
                    break
            assert received == pcm

    run(ctx, steps)
