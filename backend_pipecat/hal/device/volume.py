"""The remote device's speaker volume, remembered by HAL.

The device can only be told during a conversation, through the MCP tool its
firmware offers. So HAL keeps the level, sends it when a conversation starts and
again whenever it changes during one. Same interface as
``hal.services.volume.VolumeControl``, so the dashboard slider and HAL's
``set_volume`` tool work unchanged.
"""

from __future__ import annotations

import json
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any

from loguru import logger

from hal.device.protocol import set_volume_message

# The firmware's own default is 70, which is 15 dB below its maximum.
DEFAULT_LEVEL = 100

SendJson = Callable[[dict[str, Any]], Awaitable[bool]]


class DeviceVolume:
    """Get/set the device's speaker volume, 0-100."""

    available = True

    def __init__(self, path: Path) -> None:
        self._path = path
        self._send: SendJson | None = None
        self._request_id = 0
        self._level = self._load()

    def _load(self) -> int:
        try:
            return max(0, min(100, int(json.loads(self._path.read_text(encoding="utf-8"))["level"])))
        except FileNotFoundError:
            return DEFAULT_LEVEL
        except (OSError, ValueError, KeyError, TypeError) as exc:
            logger.error(f"Device volume {self._path} is unreadable ({exc}); using {DEFAULT_LEVEL}")
            return DEFAULT_LEVEL

    def _save(self) -> None:
        self._path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self._path.with_suffix(".tmp")
        tmp.write_text(json.dumps({"level": self._level}), encoding="utf-8")
        tmp.replace(self._path)

    async def attach(self, send: SendJson) -> None:
        """A conversation started: bring the device to the remembered level."""
        self._send = send
        await self._push()

    def detach(self) -> None:
        self._send = None

    async def _push(self) -> None:
        if self._send is not None:
            self._request_id += 1
            await self._send(set_volume_message(self._level, request_id=self._request_id))

    async def get(self) -> int:
        return self._level

    async def set(self, percent: int) -> int:
        """Set the level (clamped 0-100); outside a conversation it applies from the next one."""
        self._level = max(0, min(100, int(percent)))
        self._save()
        await self._push()
        return self._level

    async def adjust(self, delta: int) -> int:
        return await self.set(self._level + int(delta))
