#!/usr/bin/env python3
"""HAL 9000 headless: the brain with no hardware of its own.

Runs in a container (see Dockerfile / docker-compose.yml) and serves a remote
device that owns the microphone, speaker and screen. No local camera, no
local-mic wake word, no ALSA, no Hailo, no USB display link. With
CAMERA_TYPE=remote a camera board (mini_camera/) posts frames to the device
port, and HAL recognises faces and can look at the room through it.

Serves two listeners:

    STATUS_PORT  dashboard and status API (LAN only; no authentication)
    DEVICE_PORT  for devices: POST /xiaozhi/ota/ (configuration and pairing),
                 ws://.../xiaozhi/v1/ and POST /camera/v1/frame (bearer
                 DEVICE_TOKEN); this is the only port a public tunnel should reach

A conversation starts when a device connects and ends when either side hangs up.
"""

from __future__ import annotations

import asyncio
import signal

from loguru import logger

from hal.app import AppContext, configure_logging
from hal.config import HALConfig, apply_headless, load_config
from hal.status_server import start_status_server


def headless_config() -> HALConfig:
    """The environment's config, forced headless whether or not HAL_HEADLESS is set."""
    config = load_config()
    return config if config.headless else apply_headless(config)


async def main() -> None:
    config = headless_config()
    configure_logging(config.log_level)
    problems = config.validate()
    if problems:
        raise SystemExit("Config problems: " + "; ".join(problems))
    ctx = AppContext(config, enable_vision=config.vision.enabled)
    await ctx.start()
    server = await start_status_server(ctx, config.server.host, config.server.status_port)
    device_server = None
    device_watch = None
    if config.server.device_token:
        from hal.device.registry import DeviceRegistry
        from hal.device.reachability import watch_devices
        from hal.device.server import start_device_server

        ctx.devices = DeviceRegistry(config.memory.base_dir / "devices.json", preapproved=config.server.device_ids)
        device_server = await start_device_server(ctx, config.server.host, config.server.device_port)
        device_watch = asyncio.create_task(watch_devices(ctx.devices), name="hal-device-watch")
    else:
        logger.warning("DEVICE_TOKEN is not set; the device endpoint is not being served")
        if ctx.camera is not None:
            logger.warning("CAMERA_TYPE=remote but no device endpoint: the camera has nowhere to send frames")

    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        try:
            loop.add_signal_handler(sig, stop.set)
        except NotImplementedError:  # Windows
            signal.signal(sig, lambda *_: stop.set())

    logger.info("HAL 9000 headless is up; waiting for a device.")
    try:
        await stop.wait()
    finally:
        if device_watch:
            device_watch.cancel()
        await ctx.stop()
        if device_server:
            await device_server.cleanup()
        await server.cleanup()


if __name__ == "__main__":
    asyncio.run(main())
