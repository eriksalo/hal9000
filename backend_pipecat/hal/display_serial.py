"""USB serial link to the ESP32 eye: the same stream as /api/hal/ws, minus the WiFi.

The display is plugged into one of the Pi's USB ports and shows up as the
ESP32-S3's built-in "USB JTAG/serial" device. Over it we write the messages
from :mod:`hal.display_stream` as newline-delimited JSON, ~1 ms away instead of
~100 ms over WiFi and with no network needed. The display prefers this link and
falls back to the WebSocket when it goes quiet.

The display writes back a heartbeat line once a second, ``{"hal_display": <uptime ms>}``,
in between its ordinary log output (which is ignored). An uptime that goes
backwards means it rebooted, so everything is sent again.

Flashing the display over USB needs this port to itself: stop hal.service first.
"""

from __future__ import annotations

import asyncio
import glob
import json
import os
import time
from collections.abc import Callable

from loguru import logger

from hal.display_stream import TICK_SECS, DisplayStream
from hal.state import HALState

AUTO_GLOB = "/dev/serial/by-id/usb-Espressif_USB_JTAG_serial_debug_unit_*"
HEARTBEAT_KEY = "hal_display"
RETRY_SECS = 3.0
KEEPALIVE_SECS = 1.0  # the display treats the link as dead after 3 s of silence
MAX_LINE_BYTES = 4096


class LineSplitter:
    """Reassemble newline-terminated text lines from arbitrary serial chunks."""

    def __init__(self) -> None:
        self._buffer = b""

    def feed(self, data: bytes) -> list[str]:
        self._buffer += data
        *lines, self._buffer = self._buffer.split(b"\n")
        if len(self._buffer) > MAX_LINE_BYTES:  # noise without newlines: don't grow forever
            self._buffer = b""
        return [line.decode("utf-8", "replace").strip() for line in lines]


def parse_heartbeat_payload(line: str) -> dict | None:
    """A display heartbeat as a dict (uptime plus render stats), or ``None`` for logs."""
    if not line.startswith('{"' + HEARTBEAT_KEY + '"'):
        return None
    try:
        payload = json.loads(line)
        payload[HEARTBEAT_KEY] = int(payload[HEARTBEAT_KEY])
    except (ValueError, TypeError, KeyError):
        return None
    return payload


def parse_heartbeat(line: str) -> int | None:
    """Uptime in ms from a display heartbeat line, or ``None`` for anything else (logs)."""
    payload = parse_heartbeat_payload(line)
    return payload[HEARTBEAT_KEY] if payload else None


def find_port(setting: str) -> str | None:
    """Resolve DISPLAY_SERIAL_PORT: ``auto`` (find the display), ``off``, or a device path."""
    choice = setting.strip()
    if choice.lower() in ("", "off", "none", "false", "0"):
        return None
    if choice.lower() != "auto":
        return choice if os.path.exists(choice) else None
    matches = sorted(glob.glob(AUTO_GLOB))
    return matches[0] if matches else None


def open_port(path: str) -> int:
    """Open the tty raw and non-blocking, without touching DTR/RTS.

    The ESP32's USB serial resets the chip when RTS and DTR are changed one
    after the other (that is how flashing tools reboot it). A plain open leaves
    both asserted together, which does not; HUPCL is cleared so closing is quiet too.
    """
    import termios  # POSIX only; imported here so the module (and its tests) load anywhere

    fd = os.open(path, os.O_RDWR | os.O_NOCTTY | os.O_NONBLOCK)
    try:
        attrs = termios.tcgetattr(fd)
        attrs[0] = 0  # iflag: raw input
        attrs[1] = 0  # oflag: raw output
        attrs[2] = (attrs[2] | termios.CLOCAL | termios.CREAD) & ~termios.HUPCL
        attrs[3] = 0  # lflag: no echo, no canonical mode
        attrs[6][termios.VMIN] = 0  # reads return at once with whatever is there
        attrs[6][termios.VTIME] = 0
        termios.tcsetattr(fd, termios.TCSANOW, attrs)
    except Exception:
        os.close(fd)
        raise
    return fd


class DisplaySerialLink:
    def __init__(self, state: HALState, port_setting: str = "auto", *, on_seen: Callable[[], None] | None = None):
        self.state = state
        self.port_setting = port_setting
        self._on_seen = on_seen
        self._task: asyncio.Task | None = None

    async def start(self) -> None:
        if find_port(self.port_setting) is None and self.port_setting.strip().lower() != "auto":
            logger.info(f"Display USB link disabled (DISPLAY_SERIAL_PORT={self.port_setting!r})")
            return
        self._task = asyncio.create_task(self._run(), name="hal-display-serial")

    async def stop(self) -> None:
        if self._task:
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass
            self._task = None

    async def _run(self) -> None:
        while True:
            path = find_port(self.port_setting)
            if path:
                try:
                    await self._serve(path)
                except OSError as exc:  # unplugged, re-enumerated, permissions
                    logger.warning(f"Display USB link on {path} dropped: {exc}")
            await asyncio.sleep(RETRY_SECS)

    async def _serve(self, path: str) -> None:
        fd = open_port(path)
        logger.info(f"Display USB link open on {path}")
        stream = DisplayStream(self.state, keepalive_secs=KEEPALIVE_SECS)
        splitter = LineSplitter()
        last_uptime: int | None = None
        try:
            while True:
                try:
                    data = os.read(fd, 4096)  # empty = nothing waiting; a real unplug raises OSError
                except BlockingIOError:
                    data = b""
                for line in splitter.feed(data):
                    beat = parse_heartbeat_payload(line)
                    if beat is None:
                        continue
                    uptime = beat.pop(HEARTBEAT_KEY)
                    self.state.eye_stats = {**beat, "uptime_s": uptime // 1000, "at": time.time()}
                    if last_uptime is None:
                        logger.info("Eye display is talking over USB")
                    elif uptime < last_uptime:  # it rebooted and has forgotten everything
                        logger.info("Eye display restarted; resending state over USB")
                        stream = DisplayStream(self.state, keepalive_secs=KEEPALIVE_SECS)
                    last_uptime = uptime
                    if self._on_seen:
                        self._on_seen()
                for message in stream.messages(time.monotonic()):
                    payload = (json.dumps(message, separators=(",", ":")) + "\n").encode()
                    try:
                        os.write(fd, payload)
                    except BlockingIOError:
                        pass  # display is not reading (booting, flashing): drop, don't queue stale levels
                await asyncio.sleep(TICK_SECS)
        finally:
            os.close(fd)
