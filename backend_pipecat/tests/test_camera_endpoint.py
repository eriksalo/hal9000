"""The camera board's frame endpoint on the device port, over real HTTP."""

import asyncio

import pytest

pytest.importorskip("pipecat")
pytest.importorskip("av")
cv2 = pytest.importorskip("cv2")

import aiohttp  # noqa: E402
import numpy as np  # noqa: E402

from hal.config import HALConfig, LLMConfig, ServerConfig, VisionConfig, apply_headless  # noqa: E402
from hal.device.server import CAMERA_FRAME_PATH, MAX_FRAME_BYTES, start_device_server  # noqa: E402
from hal.vision.remote_camera import RemoteCamera  # noqa: E402

TOKEN = "test-token"
AUTH = {"Authorization": f"Bearer {TOKEN}", "Device-Id": "aa:bb:cc:dd:ee:01"}


class FakeContext:
    """The slice of AppContext the frame endpoint uses."""

    def __init__(self, *, remote: bool) -> None:
        vision = VisionConfig(camera_type="remote" if remote else "picamera2")
        base = HALConfig(llm=LLMConfig(api_key="sk-test"), server=ServerConfig(device_token=TOKEN), vision=vision)
        self.config = apply_headless(base)
        self.devices = None
        self.camera = RemoteCamera(self.config.vision) if remote else None
        self.interval_ms = 1000

    def camera_interval_ms(self) -> int:
        return self.interval_ms


def jpeg(width: int = 80, height: int = 60) -> bytes:
    ok, buf = cv2.imencode(".jpg", np.full((height, width, 3), 128, np.uint8))
    assert ok
    return buf.tobytes()


async def _post(ctx: FakeContext, body: bytes, headers: dict) -> tuple[int, dict]:
    runner = await start_device_server(ctx, "127.0.0.1", 0)
    url = f"http://127.0.0.1:{runner.addresses[0][1]}{CAMERA_FRAME_PATH}"
    try:
        async with aiohttp.ClientSession() as http, http.post(url, data=body, headers=headers) as response:
            return response.status, await response.json()
    finally:
        await runner.cleanup()


def test_frame_is_stored_and_reply_sets_the_pace():
    ctx = FakeContext(remote=True)
    ctx.interval_ms = 300
    status, reply = asyncio.run(_post(ctx, jpeg(), AUTH))
    assert status == 200 and reply == {"interval_ms": 300}
    frame = ctx.camera.latest_frame()
    assert frame is not None and frame.shape == (60, 80, 3)
    assert ctx.camera.info()["device_id"] == AUTH["Device-Id"]


@pytest.mark.parametrize("headers", [{}, {"Authorization": "Bearer nope"}])
def test_frame_without_the_token_is_refused(headers):
    ctx = FakeContext(remote=True)
    status, _ = asyncio.run(_post(ctx, jpeg(), headers))
    assert status == 401
    assert ctx.camera.latest_frame() is None


def test_frame_is_refused_when_remote_camera_is_off():
    status, reply = asyncio.run(_post(FakeContext(remote=False), jpeg(), AUTH))
    assert status == 503 and "CAMERA_TYPE=remote" in reply["error"]


@pytest.mark.parametrize("body", [b"", b"definitely not a jpeg"])
def test_bad_bodies_are_refused(body):
    ctx = FakeContext(remote=True)
    status, _ = asyncio.run(_post(ctx, body, AUTH))
    assert status == 400
    assert ctx.camera.latest_frame() is None


def test_oversized_frame_is_refused():
    ctx = FakeContext(remote=True)

    async def post() -> int:
        runner = await start_device_server(ctx, "127.0.0.1", 0)
        url = f"http://127.0.0.1:{runner.addresses[0][1]}{CAMERA_FRAME_PATH}"
        try:
            async with aiohttp.ClientSession() as http, http.post(url, data=b"x" * (MAX_FRAME_BYTES + 1), headers=AUTH) as response:
                return response.status
        finally:
            await runner.cleanup()

    assert asyncio.run(post()) == 413
    assert ctx.camera.latest_frame() is None


def test_camera_fault_is_kept_until_a_frame_arrives():
    ctx = FakeContext(remote=True)
    status, _ = asyncio.run(_post(ctx, b"", {**AUTH, "X-Camera-Error": "sensor did not start"}))
    assert status == 200
    assert ctx.camera.info()["problem"] == "sensor did not start"
    asyncio.run(_post(ctx, jpeg(), AUTH))
    assert "problem" not in ctx.camera.info()


def test_ota_offers_newer_firmware_and_serves_it(tmp_path):
    from hal.device.firmware import FirmwareStore
    from hal.device.registry import DeviceRegistry
    from hal.device.server import OTA_PATH
    from test_device_firmware import app_image

    ctx = FakeContext(remote=True)
    device_id = AUTH["Device-Id"]
    ctx.devices = DeviceRegistry(tmp_path / "devices.json", preapproved=(device_id,))
    ctx.firmware = FirmwareStore(tmp_path)
    (tmp_path / "hal-mini.bin").write_bytes(app_image("2.6.1"))
    body = {"application": {"version": "2.6.0"}, "board": {"name": "hal-mini"}}

    async def check() -> tuple[dict, bytes, int]:
        runner = await start_device_server(ctx, "127.0.0.1", 0)
        base = f"http://127.0.0.1:{runner.addresses[0][1]}"
        try:
            async with aiohttp.ClientSession() as http:
                async with http.post(base + OTA_PATH, json=body, headers={"Device-Id": device_id}) as response:
                    offer = (await response.json())["firmware"]
                async with http.get(offer["url"]) as response:
                    image = await response.read()
                async with http.get(base + "/firmware/nope.bin") as response:
                    return offer, image, response.status
        finally:
            await runner.cleanup()

    offer, image, missing = asyncio.run(check())
    assert offer["version"] == "2.6.1" and image == app_image("2.6.1") and missing == 404
    assert ctx.devices.approved()[0]["firmware"] == "2.6.0"
