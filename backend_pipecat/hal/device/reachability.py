"""Is a device on the network right now?

The mini only talks to HAL at boot and during a conversation, so silence says
nothing. Knock on a TCP port instead: a refusal proves it is there just as well
as an answer does.
"""

from __future__ import annotations

import asyncio
import contextlib
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from hal.device.registry import DeviceRegistry

PROBE_PORT = 80
PROBE_TIMEOUT_SECS = 4.0  # an idle ESP32 in WiFi power save can take a second to answer
PROBE_INTERVAL_SECS = 10.0


async def is_reachable(host: str, *, port: int = PROBE_PORT, timeout: float = PROBE_TIMEOUT_SECS) -> bool:
    try:
        _, writer = await asyncio.wait_for(asyncio.open_connection(host, port), timeout)
    except ConnectionRefusedError:
        return True
    except (OSError, asyncio.TimeoutError):
        return False
    writer.close()
    with contextlib.suppress(OSError):
        await writer.wait_closed()
    return True


async def watch_devices(devices: "DeviceRegistry") -> None:
    while True:
        targets = [(d["device_id"], d["ip"]) for d in devices.approved() if d.get("ip")]
        results = await asyncio.gather(*(is_reachable(ip) for _, ip in targets))
        for (device_id, _), online in zip(targets, results, strict=True):
            devices.set_online(device_id, online)
        await asyncio.sleep(PROBE_INTERVAL_SECS)
