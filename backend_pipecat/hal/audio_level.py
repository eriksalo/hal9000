"""Live loudness of the mic and of HAL's own voice, for the voice-reactive eye.

The pipeline taps (``hal/services/level_tap.py``) feed raw PCM in as it is
captured / played; the display stream samples the result ~25x a second. Levels
are perceptual (dB-mapped) and expire quickly, so the eye falls dark the moment
the audio stops instead of holding the last value.

Pure Python + numpy: no Pipecat import, so it is unit-testable anywhere.
"""

from __future__ import annotations

import math
import time
from dataclasses import dataclass

import numpy as np

INT16_FULL_SCALE = 32768.0


def pcm_level(pcm: bytes, *, floor_db: float, ceil_db: float) -> float:
    """Map 16-bit PCM loudness to 0..1: ``floor_db`` dBFS -> 0, ``ceil_db`` dBFS -> 1."""
    samples = np.frombuffer(pcm[: len(pcm) & ~1], dtype=np.int16).astype(np.float32)
    if not samples.size:
        return 0.0
    rms = float(np.sqrt(np.mean(samples * samples)))
    if rms < 1.0:
        return 0.0
    db = 20.0 * math.log10(rms / INT16_FULL_SCALE)
    return min(1.0, max(0.0, (db - floor_db) / (ceil_db - floor_db)))


@dataclass
class AudioLevels:
    """Most recent mic / voice loudness, each valid for ``hold_secs`` after its frame."""

    hold_secs: float = 0.25
    # Measured on the Pi: a quiet room sits near -47 dBFS at the mic, so the floor is
    # just above that (the eye must not stir at room noise); HAL's TTS is near full scale.
    mic_floor_db: float = -44.0
    mic_ceil_db: float = -14.0
    voice_floor_db: float = -45.0
    voice_ceil_db: float = -12.0
    _mic: float = 0.0
    _mic_at: float = 0.0
    _voice: float = 0.0
    _voice_at: float = 0.0

    def note_mic(self, pcm: bytes, now: float | None = None) -> None:
        self._mic = pcm_level(pcm, floor_db=self.mic_floor_db, ceil_db=self.mic_ceil_db)
        self._mic_at = time.monotonic() if now is None else now

    def note_voice(self, pcm: bytes, now: float | None = None) -> None:
        self._voice = pcm_level(pcm, floor_db=self.voice_floor_db, ceil_db=self.voice_ceil_db)
        self._voice_at = time.monotonic() if now is None else now

    def snapshot(self, now: float | None = None) -> tuple[float, float]:
        """Current ``(voice, mic)`` levels; a level whose audio has stopped reads 0."""
        now = time.monotonic() if now is None else now
        voice = self._voice if now - self._voice_at <= self.hold_secs else 0.0
        mic = self._mic if now - self._mic_at <= self.hold_secs else 0.0
        return voice, mic
