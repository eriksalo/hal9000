"""Shared runtime state: what HAL is doing right now.

Written by the pipeline and presence monitor, read by the status server that
feeds the ESP32 eye display and the debug UI.
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import Literal

from hal.audio_level import AudioLevels

HALMode = Literal["idle", "listening", "thinking", "speaking", "offline"]


@dataclass
class HALState:
    mode: HALMode = "idle"
    person: str | None = None
    display_name: str | None = None
    people_present: list[str] = field(default_factory=list)
    in_conversation: bool = False
    online: bool = True
    last_user_text: str = ""
    last_hal_text: str = ""
    updated_at: float = field(default_factory=time.time)
    conversation_count: int = 0
    wake_armed: bool = False
    last_wake_at: float | None = None
    volume: int | None = None  # speaker output volume 0-100, None if not controllable
    # HAL's current attitude, inferred from what it just said. Drives the ESP32
    # eye's color/motion; expires so the eye relaxes back to its base state.
    emotion: str | None = None
    emotion_until: float = 0.0
    # Live mic / voice loudness for the voice-reactive eye (fed by the pipeline taps).
    levels: AudioLevels = field(default_factory=AudioLevels)
    # Where the eye should look (screen-space x, y in -1..1; see hal/vision/gaze.py).
    # Face detection misses frames, so a target is held briefly before the eye lets go.
    gaze: tuple[float, float] | None = None
    gaze_at: float = 0.0
    gaze_hold_secs: float = 2.5
    # When any face, known or not, was last in view (monotonic).
    face_seen_at: float = float("-inf")
    # Dashboard debug overrides for the eye (see hal/eye_debug.py); {} = normal.
    eye_debug: dict = field(default_factory=dict)
    # Last one-shot eye action as (sequence, name); each stream sends a new one once.
    eye_action: tuple[int, str] = (0, "")
    # Render stats from the display's USB heartbeat (fps, paint_us, blinks, ...).
    eye_stats: dict = field(default_factory=dict)

    def set_mode(self, mode: HALMode) -> None:
        self.mode = mode
        self.updated_at = time.time()

    def set_emotion(self, emotion: str | None, ttl: float = 8.0) -> None:
        self.emotion = emotion
        self.emotion_until = time.time() + ttl if emotion else 0.0
        self.updated_at = time.time()

    def set_gaze(self, gaze: tuple[float, float] | None, now: float | None = None) -> None:
        """Record a face position; ``None`` (no face this frame) lets the last one age out."""
        if gaze is not None:
            self.gaze = gaze
            self.gaze_at = time.monotonic() if now is None else now

    def fire_eye_action(self, name: str) -> None:
        self.eye_action = (self.eye_action[0] + 1, name)

    def current_gaze(self, now: float | None = None) -> tuple[float, float] | None:
        now = time.monotonic() if now is None else now
        return self.gaze if (self.gaze is not None and now - self.gaze_at <= self.gaze_hold_secs) else None

    def display_payload(self) -> dict:
        """Payload for GET /api/hal/display (consumed by the ESP32 firmware)."""
        return {
            # Keep HAL's eye on screen at all times; the recognised name shows
            # under the eye rather than switching to the camera ("face") view.
            "mode": "eye",
            # The ESP32 string-matches "listening"/"speaking" in this field.
            "state": self.mode,
            # ``display_name`` is the recognised person, held for ~2 minutes
            # after they leave (see AppContext._display_name_loop). Only known
            # names are shown - no "Unknown" fallback from people_present.
            "person": self.person or self.display_name,
            # HAL's attitude (snarky/amused/ominous/...), or None once it expires.
            "emotion": self.emotion if (self.emotion and time.time() < self.emotion_until) else None,
        }

    def status_payload(self) -> dict:
        return {
            "mode": self.mode,
            "person": self.person,
            "people_present": self.people_present,
            "in_conversation": self.in_conversation,
            "online": self.online,
            "last_user_text": self.last_user_text,
            "last_hal_text": self.last_hal_text,
            "conversation_count": self.conversation_count,
            "wake_armed": self.wake_armed,
            "last_wake_at": self.last_wake_at,
            "volume": self.volume,
            "emotion": self.emotion if (self.emotion and time.time() < self.emotion_until) else None,
            "updated_at": self.updated_at,
        }
