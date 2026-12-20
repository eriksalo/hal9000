"""Speaker output volume via the ReSpeaker's ALSA ``PCM Playback Volume`` mixer.

HAL changes its own loudness by calling the ``set_volume`` tool (see
``hal.tools.registry``), which drives this helper. We use the hardware mixer
rather than scaling the TTS PCM so the setting is global, survives pipeline
rebuilds between conversations, and never clips.

The card is auto-detected from ``/proc/asound/cards`` (USB card numbering is not
stable), overridable via ``AUDIO_MIXER_CARD`` / ``AUDIO_MIXER_CONTROL``. Off the
Pi (no ALSA) every call is a no-op and :attr:`available` is False.
"""

from __future__ import annotations

import asyncio
import re
from pathlib import Path

from loguru import logger

# Substrings that identify the ReSpeaker's card line in /proc/asound/cards.
_CARD_HINTS = ("respeaker", "xvf3800", "array")
_PERCENT_RE = re.compile(r"\[(\d{1,3})%\]")
_CARD_LINE_RE = re.compile(r"^\s*(\d+)\s+\[")


def _detect_card() -> str | None:
    """Return the ALSA card index of the ReSpeaker as a string, or None."""
    try:
        text = Path("/proc/asound/cards").read_text()
    except OSError:
        return None
    for line in text.splitlines():
        m = _CARD_LINE_RE.match(line)
        if m and any(hint in line.lower() for hint in _CARD_HINTS):
            return m.group(1)
    return None


class VolumeControl:
    """Get/set the speaker volume as a 0-100 percentage via ``amixer``."""

    def __init__(self, card: str = "", control: str = "PCM", *, enabled: bool = True) -> None:
        self._card = (card or _detect_card()) if enabled else None
        self._control = control or "PCM"
        if not enabled:
            logger.info("VolumeControl: disabled (headless; the remote device owns its volume)")
        elif self._card is None:
            logger.info("VolumeControl: no ReSpeaker mixer found; volume control disabled")
        else:
            logger.info(f"VolumeControl: card {self._card} control '{self._control}'")

    @property
    def available(self) -> bool:
        return self._card is not None

    async def _amixer(self, *args: str) -> str | None:
        if self._card is None:
            return None
        # -M = human-perceptual (mapped) volume scale, so "50%" sounds half as loud.
        cmd = ("amixer", "-M", "-c", self._card, *args)
        try:
            proc = await asyncio.create_subprocess_exec(
                *cmd, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE
            )
            out, err = await proc.communicate()
        except FileNotFoundError:
            logger.warning("VolumeControl: amixer not installed")
            self._card = None  # stop trying
            return None
        if proc.returncode != 0:
            logger.warning(f"VolumeControl: amixer {' '.join(args)} failed: {err.decode(errors='ignore').strip()}")
            return None
        return out.decode(errors="ignore")

    @staticmethod
    def _parse_percent(text: str | None) -> int | None:
        if not text:
            return None
        m = _PERCENT_RE.search(text)
        return int(m.group(1)) if m else None

    async def get(self) -> int | None:
        """Current volume as 0-100, or None if unavailable."""
        return self._parse_percent(await self._amixer("sget", self._control))

    async def set(self, percent: int) -> int | None:
        """Set absolute volume (clamped 0-100); return the new level."""
        percent = max(0, min(100, int(percent)))
        # Unmute when raising above zero so a previously-muted switch comes back.
        extra = ("unmute",) if percent > 0 else ()
        out = await self._amixer("sset", self._control, f"{percent}%", *extra)
        return self._parse_percent(out) if out is not None else None

    async def adjust(self, delta: int) -> int | None:
        """Raise (positive) or lower (negative) volume by ``delta`` points."""
        current = await self.get()
        if current is None:
            return None
        return await self.set(current + int(delta))
