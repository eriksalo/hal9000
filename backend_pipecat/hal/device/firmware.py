"""Firmware images HAL offers its devices over the network.

Drop an app image at ``<FIRMWARE_DIR>/<board>.bin`` (``hal-mini.bin`` for the mini).
At boot a device asks HAL for its settings; when the image is newer than what the
device runs, the reply points at it and the device updates itself.
"""

from __future__ import annotations

import re
import struct
from pathlib import Path

from loguru import logger

FIRMWARE_PATH = "/firmware/"
# A build that fails to start is rolled back by the bootloader, and the device then
# asks again. Stop offering it after a few tries instead of looping forever.
MAX_OFFERS = 3

_BOARD_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}")
# ESP-IDF app image: 24-byte image header, 8-byte segment header, then esp_app_desc_t
# (magic word, secure version, 8 reserved bytes, 32-byte version string).
_IMAGE_MAGIC = 0xE9
_APP_DESC_OFFSET = 32
_APP_DESC_MAGIC = 0xABCD5432


def image_version(path: Path) -> str | None:
    """The version built into an ESP32 app image, or ``None`` if it is not one."""
    try:
        with path.open("rb") as image:
            head = image.read(_APP_DESC_OFFSET + 48)
    except OSError:
        return None
    if len(head) < _APP_DESC_OFFSET + 48 or head[0] != _IMAGE_MAGIC:
        return None
    if struct.unpack_from("<I", head, _APP_DESC_OFFSET)[0] != _APP_DESC_MAGIC:
        return None
    raw = head[_APP_DESC_OFFSET + 16 : _APP_DESC_OFFSET + 48]
    return raw.split(b"\0", 1)[0].decode("ascii", "replace") or None


def _version_key(version: str) -> tuple[int, ...] | None:
    try:
        return tuple(int(part) for part in version.split("."))
    except ValueError:
        return None


def is_newer(candidate: str, running: str) -> bool:
    """Numeric comparison; a version that is not plain numbers is never newer."""
    new, old = _version_key(candidate), _version_key(running)
    return new is not None and old is not None and new > old


class FirmwareStore:
    def __init__(self, directory: Path | None):
        self._directory = directory
        self._offers: dict[tuple[str, str], int] = {}

    def image_for(self, board: str) -> Path | None:
        if self._directory is None or not _BOARD_NAME.fullmatch(board or ""):
            return None
        path = self._directory / f"{board}.bin"
        return path if path.is_file() else None

    def available_version(self, board: str) -> str | None:
        path = self.image_for(board)
        return image_version(path) if path else None

    def offer(self, device_id: str, *, board: str, running: str) -> str | None:
        """The version to offer this device now, or ``None``. Counts the offer."""
        version = self.available_version(board)
        if version is None or not is_newer(version, running):
            return None
        key = (device_id, version)
        if self._offers.get(key, 0) >= MAX_OFFERS:
            logger.error(f"Device {device_id} still runs {running} after {MAX_OFFERS} offers of {version}; not offering it again")
            return None
        self._offers[key] = self._offers.get(key, 0) + 1
        logger.info(f"Offering firmware {version} to device {device_id} (running {running})")
        return version
