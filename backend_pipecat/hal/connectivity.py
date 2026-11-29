"""Is the outside world reachable? Decides between cloud and Hailo-only operation."""

from __future__ import annotations

import asyncio
import socket

from loguru import logger

# Probe the actual cloud services HAL depends on, by hostname. Connecting by
# hostname forces a DNS lookup, so a dead resolver reads as offline (and HAL
# falls back to the local Piper voice) even when the raw internet is reachable.
# Never probe a bare IP here: a raw-IP probe stays up through a DNS outage and
# would wrongly report "online" while every cloud API is unresolvable.
PROBE_HOSTS = (("api.anthropic.com", 443), ("api.deepgram.com", 443), ("api.cartesia.ai", 443))


async def is_online(timeout: float = 2.0) -> bool:
    """True if any cloud service resolves and accepts a TCP connection within ``timeout`` seconds."""

    def probe(host: str, port: int) -> bool:
        try:
            with socket.create_connection((host, port), timeout=timeout):
                return True
        except OSError:
            return False

    results = await asyncio.gather(*(asyncio.to_thread(probe, h, p) for h, p in PROBE_HOSTS))
    online = any(results)
    if not online:
        logger.warning("No internet connectivity detected")
    return online
