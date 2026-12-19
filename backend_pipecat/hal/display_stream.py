"""What to push to the ESP32 eye over the WebSocket, and when.

Two message shapes, both small JSON objects:

    {"mode": "eye", "state": "speaking", "person": "Erik", "emotion": null}
        The same payload as GET /api/hal/display. Sent on connect, immediately
        whenever it changes, and every ``keepalive_secs`` regardless.

    {"v": 0.42, "m": 0.0}
        Live loudness, 0..1: ``v`` = HAL's voice as it plays, ``m`` = the mic.
        Sent only while it changes, so a silent room costs nothing.

    {"dbg": {"pattern": "bars", "off": ["blink"]}}   /   {"dbg": {}}
        Dashboard debug overrides (hal/eye_debug.py), replacing the previous
        set. Sent on connect (so a stale set is cleared), whenever it changes,
        and with each keepalive while any override is active.

    {"act": "blink"}
        A one-shot from the dashboard, sent once per click.

    {"g": [0.31, -0.12]}   /   {"g": []}
        Where the eye should look: screen-space x, y in -1..1 toward the face
        HAL is attending to, or an empty list once nobody has been visible for
        a moment. Sent only when it changes; the eye keeps the last target.

The transport (aiohttp) lives in ``status_server.py``; this is the pure logic.
"""

from __future__ import annotations

from dataclasses import dataclass

from hal.state import HALState

TICK_SECS = 0.04  # 25 Hz: about one message per eye frame


@dataclass
class DisplayStream:
    state: HALState
    keepalive_secs: float = 2.0
    _last_display: dict | None = None
    _last_display_at: float = 0.0
    _last_levels: tuple[float, float] = (0.0, 0.0)
    _last_gaze: tuple[float, float] | None = None
    _last_debug: dict | None = None
    _last_action_seq: int | None = None

    def __post_init__(self) -> None:
        self._last_action_seq = self.state.eye_action[0]  # don't replay an old click on connect

    def messages(self, now: float) -> list[dict]:
        """Messages due at monotonic time ``now`` (possibly none)."""
        out: list[dict] = []
        display = self.state.display_payload()
        keepalive = False
        if display != self._last_display or now - self._last_display_at >= self.keepalive_secs:
            keepalive = self._last_display is not None
            self._last_display = display
            self._last_display_at = now
            out.append(display)
        debug = self.state.eye_debug
        if debug != self._last_debug or (keepalive and debug):
            self._last_debug = dict(debug)
            out.append({"dbg": debug})
        seq, action = self.state.eye_action
        if seq != self._last_action_seq:
            self._last_action_seq = seq
            out.append({"act": action})
        voice, mic = self.state.levels.snapshot(now)
        levels = (round(voice, 2), round(mic, 2))
        if levels != self._last_levels:
            self._last_levels = levels
            out.append({"v": levels[0], "m": levels[1]})
        gaze = self.state.current_gaze(now)
        gaze = (round(gaze[0], 2), round(gaze[1], 2)) if gaze else None
        if gaze != self._last_gaze:
            self._last_gaze = gaze
            out.append({"g": list(gaze) if gaze else []})
        return out
