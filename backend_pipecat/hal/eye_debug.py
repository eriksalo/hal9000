"""Debug overrides for the ESP32 eye, set from the :8080 dashboard.

The dashboard posts the whole override set; it is cleaned here and pushed to
the display as ``{"dbg": {...}}`` (see :mod:`hal.display_stream`). Every key is
optional and a missing key means "normal behaviour":

    pattern  "eye" or a panel test pattern (solid colors, bars, ramp, grid, scroll)
    state    force the eye's base animation (idle/listening/thinking/speaking)
    emotion  force HAL's mood overlay ("none" = no mood)
    gaze     [x, y] in -1..1: hold the eye looking there
    speed    animation time scale, 0 (frozen) .. 8
    bright   brightness multiplier, 0 .. 3
    off      effects to switch off (see EFFECTS)
    v, m     simulated voice / mic loudness, 0..1

One-shot actions (``{"act": name}``) replay a blink, the recognition flare or
the transition ring on demand.

The vocabularies here are a contract with ``esp32_display/src/main.cpp``
(``pattern_from_str``, ``eye_state_from_str``, ``emotion_from_str``, ``FX_NAMES``).
"""

from __future__ import annotations

PATTERNS = ("eye", "black", "white", "red", "green", "blue", "bars", "ramp", "grid", "scroll")
STATES = ("idle", "listening", "thinking", "speaking")
EMOTIONS = ("none", "snarky", "amused", "ominous", "pleased", "confused", "alert")
EFFECTS = (
    "blink", "flicker", "breathe", "ripple", "glint", "accent",
    "wander", "audio", "jitter", "core", "focus", "gaze",
)
ACTIONS = ("blink", "focus", "accent")


class EyeDebugError(ValueError):
    """An override the display would not understand."""


def _clamp(value: object, low: float, high: float, key: str) -> float:
    try:
        number = float(value)  # type: ignore[arg-type]
    except (TypeError, ValueError) as exc:
        raise EyeDebugError(f"{key} must be a number") from exc
    return round(max(low, min(high, number)), 3)


def _choice(body: dict, key: str, allowed: tuple[str, ...]) -> str | None:
    value = body.get(key)
    if value in (None, "", "auto"):
        return None
    if value not in allowed:
        raise EyeDebugError(f"{key} must be one of {', '.join(allowed)}")
    return str(value)


def sanitize_eye_debug(body: dict) -> dict:
    """Validate a dashboard override set, dropping keys that mean "normal"."""
    if not isinstance(body, dict):
        raise EyeDebugError("expected a JSON object")
    out: dict = {}
    pattern = _choice(body, "pattern", PATTERNS)
    if pattern and pattern != "eye":
        out["pattern"] = pattern
    for key, allowed in (("state", STATES), ("emotion", EMOTIONS)):
        value = _choice(body, key, allowed)
        if value:
            out[key] = value
    gaze = body.get("gaze")
    if gaze not in (None, []):
        if not isinstance(gaze, (list, tuple)) or len(gaze) != 2:
            raise EyeDebugError("gaze must be [x, y]")
        out["gaze"] = [_clamp(gaze[0], -1.0, 1.0, "gaze"), _clamp(gaze[1], -1.0, 1.0, "gaze")]
    for key, low, high in (("speed", 0.0, 8.0), ("bright", 0.0, 3.0)):
        if body.get(key) is not None:
            value = _clamp(body[key], low, high, key)
            if value != 1.0:
                out[key] = value
    off = body.get("off") or []
    if not isinstance(off, (list, tuple)) or any(name not in EFFECTS for name in off):
        raise EyeDebugError(f"off must be a list drawn from {', '.join(EFFECTS)}")
    if off:
        out["off"] = sorted(set(off), key=EFFECTS.index)
    for key in ("v", "m"):
        if body.get(key) is not None:
            out[key] = _clamp(body[key], 0.0, 1.0, key)
    return out


def options() -> dict:
    """The vocabularies, for the dashboard to build its controls from."""
    return {
        "patterns": list(PATTERNS),
        "states": list(STATES),
        "emotions": list(EMOTIONS),
        "effects": list(EFFECTS),
        "actions": list(ACTIONS),
    }
