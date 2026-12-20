#!/usr/bin/env python3
"""HAL 9000 headless: the brain with no hardware of its own.

Runs in a container (see Dockerfile / docker-compose.yml) and serves a remote
device that owns the microphone, speaker and screen. No camera, no local-mic
wake word, no ALSA, no Hailo, no USB display link.

Serves the status API and dashboard. Conversations need a transport from a
connected device; until one is attached, /api/hal/start answers 503.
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
    ctx = AppContext(config, enable_vision=False)
    await ctx.start()
    server = await start_status_server(ctx, config.server.host, config.server.status_port)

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
        await ctx.stop()
        await server.cleanup()


if __name__ == "__main__":
    asyncio.run(main())
